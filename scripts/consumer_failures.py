"""Inspect/recover an owner's retained inputs through its trusted local API."""
import argparse
import json
from urllib.request import Request, urlopen


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="Internal owner base URL, e.g. http://localhost:8002")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    show = commands.add_parser("show")
    show.add_argument("id")
    for kind in ("retry", "reject"):
        action = commands.add_parser(kind)
        action.add_argument("id")
        action.add_argument("--actor", required=True)
        action.add_argument("--reason", required=True)
        action.add_argument("--request-id")
    args = parser.parse_args()
    url = args.url.rstrip("/") + "/internal/consumer-failures"
    data = None
    if args.command != "list":
        url += "/" + args.id
    if args.command in {"retry", "reject"}:
        url += "/actions"
        data = json.dumps({"action": args.command, "actor": args.actor, "reason": args.reason,
                           "request_id": args.request_id}).encode()
    request = Request(url, data=data, headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=15) as response:
        print(json.dumps(json.load(response), indent=2))


if __name__ == "__main__":
    main()
