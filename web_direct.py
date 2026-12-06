#!/usr/bin/env python3
"""Web DIRECT check: is every website on our list still validated?

A website is "validated" when BOTH are true:
  1. its ads.txt has a line  copper6.com, <ID>, DIRECT  with one of its Copper6 IDs, and
  2. that ID is listed in https://copper6.com/sellers.json.

Usage:
    python3 web_direct.py                         # check every website, save results, rebuild the page
    python3 web_direct.py --add "site.com 12345"  # add a website (ID optional: read from its ads.txt)
    python3 web_direct.py --remove site.com       # stop checking a website
    python3 web_direct.py --page-only             # only rebuild the page from saved results

Files (next to this script):
    web_direct_domains.txt   one website per line, followed by its Copper6 DIRECT ID(s)
    web_direct_state.json    latest result per website (status, what was found, since when)
    web_direct_changes.jsonl every time a website's status changed
    web_direct_runs.jsonl    one line per check with the totals
    web_direct.html          the page (also written to --page-out for the website)

Stdlib only — no pip install needed.
"""
import argparse
import concurrent.futures as cf
import datetime as dt
import gzip
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path


BASE = Path(__file__).resolve().parent
DOMAINS_FILE = BASE / "web_direct_domains.txt"
STATE_FILE = BASE / "web_direct_state.json"
CHANGES_LOG = BASE / "web_direct_changes.jsonl"
RUNS_LOG = BASE / "web_direct_runs.jsonl"
PAGE = BASE / "web_direct.html"
TEMPLATE = BASE / "web_direct_template.html"
SELLERS_URL = "https://copper6.com/sellers.json"
OUR_DOMAIN = "copper6.com"
# a normal browser name: many sites block unknown robots from reading ads.txt
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")

# status -> shown on the page
VALIDATED = "validated"
GOOD = (VALIDATED, "validated_other")
STATUSES = {
    VALIDATED: "Validated",
    "validated_other": "Validated with a different ID",
    "not_in_sellers": "ID not in our sellers.json",
    "id_changed": "DIRECT ID not in our sellers.json",
    "not_direct": "Our ID is RESELLER, not DIRECT",
    "line_removed": "No copper6.com DIRECT line",
    "no_ads_txt": "No ads.txt",
    "unreachable": "Couldn't check",
}


def ssl_context():
    """Default CA store, falling back to certifi or the macOS system bundle."""
    ctx = ssl.create_default_context()
    if ctx.cert_store_stats()["x509_ca"]:
        return ctx
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        pass
    if Path("/etc/ssl/cert.pem").exists():
        return ssl.create_default_context(cafile="/etc/ssl/cert.pem")
    return ctx


def normalize_domain(text):
    """Accept "example.com", "https://www.example.com/ads.txt", etc. Returns "" if invalid."""
    d = text.strip().lower().replace("https://", "").replace("http://", "").split("/", 1)[0]
    d = d.removeprefix("www.")
    return d if re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", d) else ""


def read_jsonl(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def utc_today():
    """All dates are UTC days."""
    return dt.datetime.now(dt.timezone.utc).date().isoformat()


# ---------- list ----------

def load_list():
    """{domain: [ids]} in file order."""
    out = {}
    if not DOMAINS_FILE.exists():
        return out
    for line in DOMAINS_FILE.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = re.split(r"[\s,;]+", line)
        d = normalize_domain(parts[0])
        if d:
            ids = [p for p in parts[1:] if p]
            out[d] = list(dict.fromkeys(out.get(d, []) + ids))
    return out


def save_list(entries):
    header = [l for l in (DOMAINS_FILE.read_text().splitlines() if DOMAINS_FILE.exists() else [])
              if l.startswith("#")]
    body = [f"{d} {' '.join(ids)}".strip() for d, ids in entries.items()]
    DOMAINS_FILE.write_text("\n".join(header + body) + "\n")


# ---------- fetch ----------

def _get(url, timeout=25, verify=True):
    req = urllib.request.Request(url, headers={
        "User-Agent": BROWSER_UA, "Accept": "text/plain,*/*;q=0.8", "Accept-Encoding": "gzip"})
    ctx = ssl_context() if verify else ssl._create_unverified_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        raw = resp.read(5_000_000)
        if resp.headers.get("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        return resp.headers.get("Content-Type", ""), raw.decode("utf-8-sig", errors="replace")


def looks_like_ads_txt(ctype, text):
    head = text.lstrip()[:500].lower()
    if head.startswith(("<!doctype", "<html", "<?xml", "{")) or "<head" in head or "<body" in head:
        return False
    return "html" not in ctype.lower() or "," in text


def fetch_ads_txt(domain):
    """Returns (text, None) or (None, reason). reason starts with 'missing' when the site has no ads.txt."""
    errors = []
    for url in (f"https://{domain}/ads.txt", f"https://www.{domain}/ads.txt", f"http://{domain}/ads.txt"):
        try:
            try:
                ctype, text = _get(url)
            except urllib.error.URLError as e:
                # ads.txt is a public file: a site with a broken certificate still counts
                if "CERTIFICATE_VERIFY_FAILED" not in str(e):
                    raise
                ctype, text = _get(url, verify=False)
            if looks_like_ads_txt(ctype, text):
                return text, None
            # a web page instead of the file is usually a bot check, so we can't tell
            errors.append("the site sent back a web page (probably a bot check) instead of its ads.txt")
        except urllib.error.HTTPError as e:
            errors.append(f"missing: HTTP {e.code}" if e.code in (404, 410) else f"HTTP {e.code}")
        except Exception as e:  # timeouts, DNS, TLS, ...
            errors.append(f"{type(e).__name__}: {getattr(e, 'reason', e)}")
    # "missing" only if every try clearly said so; any block/timeout means we couldn't tell
    if all(e.startswith("missing") for e in errors):
        return None, errors[0]
    return None, next(e for e in errors if not e.startswith("missing"))


def copper6_lines(text):
    """[(id, relationship)] for every copper6.com line in an ads.txt."""
    out = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 3 and parts[0].lower() == OUR_DOMAIN:
            out.append((parts[1], parts[2].upper()))
    return list(dict.fromkeys(out))


def fetch_our_sellers():
    _, text = _get(SELLERS_URL, timeout=60)
    data = json.loads(text)
    return {str(s.get("seller_id", "")).strip(): s for s in data.get("sellers", [])}


# ---------- check ----------

def judge(domain, ids, sellers):
    """Check one website. Returns a result dict."""
    text, err = fetch_ads_txt(domain)
    res = {"domain": domain, "ids": ids, "found": [], "seller": None, "detail": ""}
    if text is None:
        res["status"] = "no_ads_txt" if err.startswith("missing") else "unreachable"
        res["detail"] = err.removeprefix("missing: ")
        return res
    lines = copper6_lines(text)
    res["found"] = [f"{i}, {r}" for i, r in lines]
    direct = [i for i, r in lines if r == "DIRECT"]
    ours_direct = [i for i in ids if i in direct]
    other_direct = [i for i in direct if i not in ids]
    if ok := [i for i in ours_direct if i in sellers]:
        res["status"] = VALIDATED
        res["matched"] = ok[0]
    elif ok := [i for i in other_direct if i in sellers]:
        # still a Copper6 DIRECT line that our sellers.json backs up, just not the ID on our list
        res["status"] = "validated_other"
        res["matched"] = ok[0]
        s = sellers[ok[0]]
        res["detail"] = (f"DIRECT with {ok[0]} ({s.get('seller_type', '')} · {s.get('domain', '')})"
                         + (f"; {', '.join(ours_direct)} is DIRECT but not in our sellers.json" if ours_direct
                            else f" instead of {', '.join(ids)}"))
    elif ours_direct:
        res["status"] = "not_in_sellers"
        res["detail"] = f"{', '.join(ours_direct)} is DIRECT in ads.txt but not in copper6.com/sellers.json"
    elif other_direct:
        res["status"] = "id_changed"
        res["detail"] = f"DIRECT with {', '.join(other_direct)}, which is not in copper6.com/sellers.json"
    elif any(i in ids for i, _ in lines):
        res["status"] = "not_direct"
    else:
        res["status"] = "line_removed"
        if lines:
            res["detail"] = "only RESELLER copper6.com lines, none with our ID"
    sid = res.get("matched") or next((i for i in ids if i in sellers), None)
    if sid:
        s = sellers[sid]
        res["seller"] = {"id": sid, "type": s.get("seller_type", ""), "domain": s.get("domain", ""),
                         "name": s.get("name", "")}
    return res


def check(entries, sellers, workers=32):
    with cf.ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(judge, d, ids, sellers): d for d, ids in entries.items()}
        results = {}
        for f in cf.as_completed(futs):
            d = futs[f]
            try:
                results[d] = f.result()
            except Exception as e:
                results[d] = {"domain": d, "ids": entries[d], "found": [], "seller": None,
                              "status": "unreachable", "detail": f"{type(e).__name__}: {e}"}
    # one retry for the ones we couldn't reach: sites have bad moments
    retry = [d for d, r in results.items() if r["status"] == "unreachable"]
    if retry:
        with cf.ThreadPoolExecutor(8) as ex:
            for r in ex.map(lambda d: judge(d, entries[d], sellers), retry):
                results[r["domain"]] = r
    return results


def load_state():
    return json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}


def save_results(results, run_date, now):
    """Merge into state, log status changes and the run totals."""
    state = load_state()
    changes = []
    for d, r in results.items():
        old = state.get(d, {})
        prev = old.get("status")
        r["checked"] = now
        r["since"] = old.get("since", run_date) if prev == r["status"] else run_date
        r["last_validated"] = run_date if r["status"] in GOOD else old.get("last_validated")
        r["added"] = old.get("added", run_date)
        # a site we couldn't reach keeps its last known answer in view
        if r["status"] == "unreachable" and prev and prev != "unreachable":
            r["last_known"] = prev
        elif r["status"] == "unreachable":
            r["last_known"] = old.get("last_known")
        if prev and prev != r["status"]:
            # "was validated" also covers a site that blocked a check in between
            was_ok = prev in GOOD or (prev == "unreachable" and old.get("last_known") in GOOD)
            changes.append({"date": run_date, "domain": d, "from": prev, "to": r["status"],
                            "was_validated": was_ok, "detail": r.get("detail", ""),
                            "found": r.get("found", [])})
        state[d] = r
    STATE_FILE.write_text(json.dumps(dict(sorted(state.items())), indent=1, ensure_ascii=False) + "\n")
    if changes:
        with CHANGES_LOG.open("a") as f:
            for c in changes:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
    totals = {s: 0 for s in STATUSES}
    for r in state.values():
        totals[r["status"]] += 1
    with RUNS_LOG.open("a") as f:
        f.write(json.dumps({"date": run_date, "time": now, "checked": len(results), **totals}) + "\n")
    return changes


# ---------- page ----------

def build_page(out=None):
    entries = load_list()
    state = load_state()
    data = {
        "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"),
        "statuses": STATUSES,
        "sites": [state.get(d) or {"domain": d, "ids": ids, "status": "pending", "found": []}
                  for d, ids in entries.items()],
        "changes": read_jsonl(CHANGES_LOG)[-2000:],
        "runs": read_jsonl(RUNS_LOG)[-120:],
        "repo": os.environ.get("GITHUB_REPOSITORY"),
    }
    # the list wins: keep the IDs from the file even if the state is older
    for s in data["sites"]:
        s["ids"] = entries.get(s["domain"], s.get("ids", []))
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    page = TEMPLATE.read_text().replace("/*__DATA__*/null", payload)
    (Path(out) if out else PAGE).write_text(page)


# ---------- add / remove ----------

def manage(add, remove):
    """Used by the page's Add / Remove buttons (through GitHub). Exits non-zero with a message on failure."""
    entries = load_list()
    if remove:
        d = normalize_domain(remove)
        if d not in entries:
            sys.exit(f"{remove.strip()} is not on the list.")
        del entries[d]
        save_list(entries)
        state = load_state()
        state.pop(d, None)
        STATE_FILE.write_text(json.dumps(state, indent=1, ensure_ascii=False) + "\n")
        print(f"Removed {d}.")
        return
    parts = re.split(r"[\s,;]+", add.strip())
    d = normalize_domain(parts[0])
    if not d:
        sys.exit(f"'{parts[0]}' doesn't look like a website. Try something like example.com")
    ids = [p for p in parts[1:] if p]
    if bad := [i for i in ids if not re.fullmatch(r"[A-Za-z0-9_-]+", i)]:
        sys.exit(f"'{bad[0]}' doesn't look like a seller ID.")
    if d in entries and (not ids or set(ids) <= set(entries[d])):
        sys.exit(f"{d} is already on the list.")
    sellers = fetch_our_sellers()
    if not ids:
        text, err = fetch_ads_txt(d)
        if text is None:
            sys.exit(f"Couldn't read {d}/ads.txt ({err}). Add it with its ID to track it anyway.")
        direct = [i for i, r in copper6_lines(text) if r == "DIRECT"]
        # prefer the website's own seller entry, then any ID our sellers.json backs up
        own = [i for i in direct if normalize_domain(sellers.get(i, {}).get("domain", "")) == d]
        ids = own or [i for i in direct if i in sellers] or direct
        if not ids:
            sys.exit(f"{d}/ads.txt has no copper6.com DIRECT line. Add it with its ID to track it anyway.")
    entries[d] = list(dict.fromkeys(entries.get(d, []) + ids))
    save_list(entries)
    today = utc_today()
    r = check({d: entries[d]}, sellers)[d]
    save_results({d: r}, today, dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"))
    print(f"Added {d} (ID {', '.join(entries[d])}): {STATUSES[r['status']]}"
          + (f" ({r['detail']})" if r.get("detail") else "") + ".")


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--add", metavar='"SITE [ID ...]"', help="add a website (IDs optional)")
    ap.add_argument("--remove", metavar="SITE", help="stop checking a website")
    ap.add_argument("--page-only", action="store_true", help="only rebuild the page")
    ap.add_argument("--page-out", help="also write the page to this path (used for the website)")
    ap.add_argument("--date", help="UTC day to file the results under (default: today, UTC)")
    args = ap.parse_args()
    if args.add or args.remove:
        manage(args.add, args.remove)
    elif not args.page_only:
        run_date = args.date or utc_today()
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")
        try:
            sellers = fetch_our_sellers()
        except Exception as e:
            sys.exit(f"Couldn't read {SELLERS_URL}: {e}")
        results = check(load_list(), sellers)
        changes = save_results(results, run_date, now)
        counts = {}
        for r in results.values():
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        print(f"Checked {len(results)} websites against {len(sellers)} sellers: "
              + ", ".join(f"{STATUSES[s]} {n}" for s, n in counts.items()))
        for c in changes:
            print(f"  {c['domain']}: {STATUSES.get(c['from'], c['from'])} -> {STATUSES[c['to']]}")
    build_page()
    if args.page_out:
        build_page(args.page_out)


if __name__ == "__main__":
    main()
