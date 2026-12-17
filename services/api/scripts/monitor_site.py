"""Run on a separate host. Check the public website without a user account or API key."""
import argparse
from datetime import datetime, timezone
import json
import os
import time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


def check(base, timeout):
    issues = []
    for path, code in (("/", "homepage"), ("/api/health/ready", "database_or_api")):
        try:
            request = Request(base + path, headers={"Cache-Control": "no-cache"})
            with urlopen(request, timeout=timeout) as response:
                data = response.read(1024 * 1024)
                if path == "/":
                    valid = b"/assets/preview-app.js" in data
                else:
                    valid = json.loads(data).get("ready") is True
                if not valid:
                    issues.append(code)
        except (OSError, ValueError, AttributeError):
            issues.append(code)
    return issues


def publish(event, webhook):
    body = json.dumps(event).encode()
    print(body.decode(), flush=True)
    if webhook:
        request = Request(webhook, data=body, headers={"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=5):
                pass
        except (OSError, ValueError):
            print("Monitor webhook delivery failed. Retrying next cycle.", flush=True)
            return False
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("site", help="Website origin, e.g. https://example.org")
    parser.add_argument("--once", action="store_true", help="Single read-only check, no webhook")
    parser.add_argument("--interval", type=int, default=30)
    args = parser.parse_args()
    base = args.site.rstrip("/")
    url = urlsplit(base)
    if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
            or url.query or url.fragment or url.path or args.interval < 10):
        parser.error("Use an HTTP(S) origin and interval >= 10 seconds")
    hook = "" if args.once else os.environ.get("MONITOR_WEBHOOK_URL", "")
    if hook and not hook.startswith("https://"):
        parser.error("Webhook delivery requires HTTPS")
    previous = []
    while True:
        issues = check(base, timeout=5)
        event = {"site": base, "time": datetime.now(timezone.utc).isoformat(),
                 "state": "down" if issues else "healthy", "issues": issues}
        if args.once:
            publish(event, "")
            return int(bool(issues))
        if issues != previous and publish(event, hook):
            previous = issues
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
