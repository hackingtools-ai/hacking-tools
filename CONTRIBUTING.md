# Contributing

Thank you for helping keep this list accurate.

## How tools are added

Tools, categories, and guides in this repository are reviewed and published on [hackingtools.ai](https://hackingtools.ai) first. A scheduled GitHub Action then syncs the published catalog into `data/tools.json` and regenerates `README.md`.

Direct pull requests that edit `README.md` or `data/tools.json` are not accepted. Those files are generated.

## Suggest a tool

Open a [Suggest a tool](https://github.com/hackingtools-ai/hacking-tools/issues/new?template=suggest-tool.yml) issue with:

- Tool name
- Official website URL
- Category
- Pricing, if you know it
- Whether the tool is open source, if you know it
- One factual sentence describing what the tool does
- Confirmation that it is a legitimate security tool for authorized use

Submissions are reviewed on hackingtools.ai. If a tool is published there, it will appear here on the next sync.

## Report a problem

Open a [Report a problem](https://github.com/hackingtools-ai/hacking-tools/issues/new?template=report-problem.yml) issue for a dead link, incorrect summary, wrong category, or other catalog error.

## What this list does not accept

Do not suggest phishing kits, credential stealers, card generators, DDoS or booter services, fake-star repositories, or other tools whose primary purpose is unauthorized access or abuse.

## Code changes

Fixes to `scripts/` or the GitHub workflow are welcome as pull requests. Keep dependencies minimal and prefer the Python 3 standard library.

## Authorized use

Every listing is for authorized security testing, research, and education. Only use these tools on systems you own or have explicit permission to test.
