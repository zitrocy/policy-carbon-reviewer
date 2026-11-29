# GitHub Actions example (experimental)

This folder is a **starting point**, not a production integration.

## Tested locally

The helper script was run on 2026-11-29 against bundled synthetic samples:

```bash
python examples/github-actions/run_review_comment.py \
  --sample samples/2-compare-allowed.json \
  --out /tmp/carbon-review.md
```

It prints a markdown comment from `run_review` (offline summary when no
`GEMINI_API_KEY` is set). Nothing is posted anywhere.

## Not tested

- Creating a real Terraform plan in CI
- `gh pr comment` or any other GitHub API call
- A GitHub App installation
- This workflow file running on GitHub-hosted runners

Copy `policy-carbon-review.yml` into `.github/workflows/` only after you have
adapted the Terraform steps and tried the comment post yourself. The reviewer
output is advisory and does not change infrastructure or pull requests.
