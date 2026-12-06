# Web DIRECT validated websites

**Dashboard:** https://arielcopper6.github.io/web-direct-monitor/

Every night (00:20 UTC) GitHub checks every website in `web_direct_domains.txt`.
A website is **validated** when both are true:

1. its ads.txt has `copper6.com, <ID>, DIRECT` with its Copper6 ID, and
2. that ID is listed in https://copper6.com/sellers.json.

The page lists **only the validated websites** (lost ones are tracked in the weekly Adtimizer dashboard).
Every website on the list is still checked each night, and it shows up again as soon as it validates.
- Alert at the top: websites that were validated and lost it in the last 7 days, with what changed in their ads.txt.
- "Different ID": still validated, but with a Copper6 DIRECT ID other than the one on the list.
- "Couldn't check tonight": the site blocked us or timed out; it stays on the page from its last check.

The list started from the "Gal" tab of Copper6_Web_DIRECT_Validated_Nov23 (598 websites, all validated on Nov 23, 2026).
All dates are UTC days. It runs on GitHub, so your Mac can be off.

## Adding or removing a website
On the page, type `example.com` or `example.com 12345` and click **Add website** (without an ID, the
Copper6 DIRECT ID is read from the website's ads.txt), or click **Remove** on a row (type a website and click **Remove website** for one that isn't on the page). The first time,
the page asks for a GitHub key (the same one the Sellers.json Monitor uses). About 2 minutes later the
page updates. Only people added to the project on GitHub can change the list
(Settings → Collaborators).

## Check now
On GitHub: Actions → Web DIRECT check → **Run workflow**.

## Files
- `web_direct_domains.txt` the list: website, then its Copper6 DIRECT ID(s)
- `web_direct_state.json` latest result per website
- `web_direct_changes.jsonl` every status change
- `web_direct_runs.jsonl` totals per check
- `web_direct.py` the check (Python, no installs needed), `web_direct_template.html` the page
- `.github/workflows/update.yml` the nightly job
