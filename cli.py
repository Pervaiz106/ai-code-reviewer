"""Review a pull request or a local diff from the command line.

  python cli.py https://github.com/owner/repo/pull/123                 # print the review
  python cli.py https://github.com/owner/repo/pull/123 --post          # post it on the PR
  git diff main | python cli.py -                                       # review a local diff
  python cli.py <url> --mode single --no-verify --json                 # baseline, JSON output
"""
import argparse
import json
import sys

from reviewer import observability
from reviewer.github_client import GitHub, GitHubError, parse_pr_url
from reviewer.pipeline import Reviewer, already_reviewed, format_comment, format_summary, post_review


def main():
    for stream in (sys.stdin, sys.stdout, sys.stderr):      # Windows pipes default to cp1252: no emoji, no Urdu
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    p = argparse.ArgumentParser(description="Multi-agent AI code review")
    p.add_argument("target", help="Pull request link, or '-' to read a diff from stdin")
    p.add_argument("--mode", choices=["multi", "single"], default=None, help="Default: REVIEW_MODE (multi)")
    p.add_argument("--no-verify", action="store_true", help="Skip the verifier agent")
    p.add_argument("--post", action="store_true", help="Post the review on GitHub (needs GITHUB_TOKEN)")
    p.add_argument("--json", action="store_true", help="Print JSON")
    args = p.parse_args()
    if args.post and args.target == "-":
        p.error("--post needs a pull request link")

    reviewer = Reviewer()
    kw = {"mode": args.mode, "verify": False if args.no_verify else None}
    try:
        if args.target == "-":
            result, pr, gh = reviewer.review_diff(sys.stdin.read(), **kw), None, None
        else:
            gh = GitHub()
            pr = gh.pull_request(*parse_pr_url(args.target))
            if args.post and already_reviewed(gh, args.target, pr):
                print("This commit was already reviewed.", file=sys.stderr)
                return
            result, pr = reviewer.review_pull_request(args.target, gh=gh, pr=pr, **kw)
    except (GitHubError, ValueError, RuntimeError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    observability.record(result, "cli")

    if args.json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    else:
        print(format_summary(result))
        for f in result.inline:
            print(f"\n--- {f.path}:{f.line} ---\n{format_comment(f)}")

    if args.post:
        try:
            posted = post_review(gh, args.target, result, pr)
            print("Posted review on GitHub." if posted else "This commit was already reviewed.", file=sys.stderr)
        except GitHubError as e:
            print(f"Could not post review: {e}", file=sys.stderr)
            sys.exit(1)


if __name__ == "__main__":
    main()
