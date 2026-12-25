# Reporting a security problem

Thank you for looking. This is a small studio, and a quiet report reaches a person who will
act on it.

## How to report

Email **info@seeingsites.com** with "security" in the subject. Tell us what you found, which
site, app or repository it affects, and enough detail to reproduce it — a request, a short
script, or a few steps is ideal.

Where GitHub's **private vulnerability reporting** is turned on for a repository, the
*Security* tab's "Report a vulnerability" button works too, and keeps the report between us
until there is a fix.

Please do not open a public issue for something that puts people's accounts or data at risk.
Anything else — a crash, a wrong rule in a game, a typo — is welcome as an ordinary issue.

## What to expect

- We read reports as they arrive and aim to reply within a few days.
- If the problem is real, we will tell you what we are doing about it and when it ships.
- We will credit you by name or handle when the fix goes out, unless you would rather we did not.
- There is no bounty programme, and no legal action against anyone who reports in good faith and
  stays within the lines below.

## Scope

In scope: our sites and services (`seeingsites.com`, `*.seeingsites.net`, `gainz.win`,
`lastration.dev`), the apps and games we publish for Windows, macOS, Linux, iOS and Android, and
the code in our repositories.

Out of scope, because they are not ours to fix: findings in GitHub, Cloudflare, Apple, Google or
any other provider we build on — report those to them; and reports that are only the output of a
scanner, with nothing shown to be exploitable.

## Please do not

- Run denial-of-service tests, send floods of traffic, or try to degrade a service for others.
- Touch accounts or data that are not yours. If a bug exposes somebody else's data, stop, and
  tell us what you saw rather than collecting it.
- Use social engineering, or go after our accounts with anyone else's provider.

## Dependencies

Dependency updates arrive as pull requests from Dependabot. Minor and patch updates merge
themselves once every check on the tested commit is green; a major update waits for a person to
read it. If you believe a library we ship is vulnerable in a way that reaches our users, say so
in your report rather than opening a pull request that bumps it — the version is rarely the whole
story.
