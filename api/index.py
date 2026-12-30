# xdownder.py
# ... (আগের সব ইমপোর্ট, কালার, হেল্পার, ব্যানার, FFMPEG ডিটেকশন অপরিবর্তিত) ...

# ═══════════════════════════════════════════════════════════════
# ─── TERABOX DOWNLOADER (Direct Scraping) ─────────────────────
# ═══════════════════════════════════════════════════════════════
# Ported from github.com/Sudhirxd/terabox-dl
# Uses curl_cffi to impersonate Chrome and scrape TeraBox directly — no API key, no middleman.

DEFAULT_NDUS = "Yvl6bdSpeHuiuyUXTBP1GgMMiV0EZ_XLiGf95NU1"   # ← আপনার ndus এখানে বসানো হলো

TERABOX_COOKIES_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "cookies.txt"
)

# ─── Cookie Handling ──────────────────────────────────────────
def parse_netscape_cookies(content):
    """Parse Netscape/Mozilla cookie file format into {name: value} dict."""
    cookies = {}
    for line in content.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7:
            cookies[parts[5].strip()] = parts[6].strip()
    return cookies


def load_terabox_cookies():
    """
    Load cookies for TeraBox auth.
    Priority: cookies.txt next to script → env vars → hardcoded ndus fallback.
    """
    # 1) cookies.txt beside the script
    if os.path.exists(TERABOX_COOKIES_PATH):
        try:
            with open(TERABOX_COOKIES_PATH, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
            if "\t" in content:
                parsed = parse_netscape_cookies(content)
                if parsed:
                    return parsed
        except Exception:
            pass

    # 2) Environment variables
    for env_key in ["TERABOX_COOKIES", "COOKIE_JSON", "NDUS"]:
        val = os.environ.get(env_key)
        if val:
            if "=" in val:
                result = {}
                for pair in val.split(";"):
                    pair = pair.strip()
                    if "=" in pair:
                        k, v = pair.split("=", 1)
                        result[k.strip()] = v.strip()
                if result:
                    return result
            return {"ndus": val.strip()}

    # 3) Hardcoded fallback ndus
    return {"ndus": DEFAULT_NDUS}


# ─── URL / Token Extraction ─────────────────────────────────
def extract_surl(url_or_surl):
    """Extract (surl_param, short_url) from any TeraBox URL format or raw surl key."""
    s = unquote(str(url_or_surl or "").strip())
    param_match = re.search(r'[?&]surl=([a-zA-Z0-9_-]+)', s)
    if param_match:
        key = param_match.group(1)
    else:
        path_match = re.search(r'/(?:s|share|filelist)/([a-zA-Z0-9_-]+)', s)
        if path_match:
            key = path_match.group(1)
        else:
            key = s
    key = re.sub(r'[^a-zA-Z0-9_-]', '', key)
    if key.startswith("1") and len(key) > 1:
        short_url = key[1:]
        surl_param = key
    else:
        short_url = key
        surl_param = "1" + key
    return surl_param, short_url


def extract_jstoken(html_text):
    """Extract jsToken from TeraBox page HTML using multiple regex fallbacks."""
    patterns = [
        r'fn%28%22(.*?)%22%29',
        r'fn\("([^"]+)"\)',
        r'jsToken\s*=\s*["\']([^"\']+)["\']',
        r'jsToken["\']?\s*:\s*["\']([^"\']+)["\']',
        r'window\.jsToken\s*=\s*["\']([^"\']+)["\']',
    ]
    for pattern in patterns:
        match = re.search(pattern, html_text)
        if match and match.group(1):
            return match.group(1)
    return None


# ─── Core Resolver ──────────────────────────────────────────
def tera_resolve(surl_or_url):
    """
    Resolve a TeraBox link directly via scraping.
    Returns (data_dict, error_string) — one will be None.
    """
    from curl_cffi import requests as cffi_requests

    surl_or_url = unquote(str(surl_or_url or "").strip())
    surl_param, short_url = extract_surl(surl_or_url)
    cookies = load_terabox_cookies()
    session = cffi_requests.Session(impersonate="chrome120")
    session.cookies.update(cookies)

    # ... আপনার বাকি কোড (jsToken বের করা, /share/list, /share/download, ফোল্ডার ট্রাভার্সাল) হুবহু অপরিবর্তিত ...
