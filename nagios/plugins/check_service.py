#!/usr/bin/env python3
import urllib.request, sys

def check(url):
    try:
        resp = urllib.request.urlopen(url, timeout=5)
        if resp.status == 200:
            print(f"OK - 200 OK from {url}")
            sys.exit(0)
        else:
            print(f"WARNING - HTTP {resp.status} from {url}")
            sys.exit(1)
    except Exception as e:
        print(f"CRITICAL - {e}")
        sys.exit(2)

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: check_service.py <url>")
        sys.exit(3)
    check(sys.argv[1])
