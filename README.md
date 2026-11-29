# lambdatune

lambdatune reads AWS Lambda `REPORT` log lines and summarizes each function at each memory size: duration percentiles, cold-start rate, memory headroom, and an example cost per million invocations. It flags functions that look over-provisioned or under-provisioned and suggests a memory size with about 20% headroom, plus the list-price difference if billed duration stays the same.

Python 3.9+, no runtime dependencies.

## Install

```bash
pip install .
```

From a checkout:

```bash
pip install -e ".[dev]"
```

## Demo

The samples in `examples/` are synthetic. `reports.log` is plain text (an `orders-api` function and an arm64 `thumbnail` function). `cloudwatch-billing.json` is a CloudWatch Logs subscription export. `healthcheck.jsonl` is one Lambda `platform.report` record per line.

```bash
lambdatune examples/reports.log examples/cloudwatch-billing.json examples/healthcheck.jsonl
```

```text
lambdatune 0.1.0
Prices are EXAMPLE us-east-1 list prices (USD). Verify at https://aws.amazon.com/lambda/pricing/ before use.
Cost uses Billed Duration as written. On current Lambda billing that already includes Init Duration, so init time is not added again.

FUNCTION        ARCH      MB   N   COLD     P50     P95     P99  BILLED  PEAK  HEADROOM  STATUS  SUGGEST    $/1M    DELTA
--------------  ------  ----  --  -----  ------  ------  ------  ------  ----  --------  ------  -------  ------  -------
billing-worker  x86_64   256  12  25.0%   16.85   41.58   47.44   66.17   240     6.25%  under       300  0.4757  +0.0474
healthcheck     x86_64   128   8  12.5%    4.20    7.60    8.08   16.88    40    68.75%  over       128*  0.2352   0.0000
orders-api      x86_64  1024  12  16.7%   36.62  111.71  134.50   80.83   180    82.42%  over        225  1.5472  -1.0512
thumbnail       arm64    512  12   8.3%  100.12  238.05  255.61  141.00   400    21.88%  ok          500  1.1400  -0.0220

4 groups: 2 over-provisioned, 1 under-provisioned, 1 ok.
Suggested memory is ceil(peak Max Memory Used / 0.80), clamped to 128-10240 MB, so the peak sits at about 80% of the new size (20% headroom).
Headroom = (Memory Size - peak Max Memory Used) / Memory Size. over is headroom > 50%; under is headroom < 10%.
* suggestion clamped to the 128 MB minimum or the 10240 MB maximum.
$/1M is the example list price of one million invocations: mean BILLED milliseconds at the configured memory, plus the request price. The free tier is not subtracted. DELTA is the suggestion minus the current price if billed duration stays the same.
```

`orders-api` is configured for 1024 MB and peaked at 180 MB (82% unused), so the suggestion is 225 MB. At the same billed duration that is about $1.05 less per million invocations. `billing-worker` peaked at 240 MB of 256 MB, so it is under-provisioned; 300 MB would add about $0.05 per million invocations if duration does not fall. `healthcheck` is over-provisioned but already at the 128 MB minimum, so the suggestion is clamped and the delta is zero. `thumbnail` is inside the ok band.

`BILLED` is the mean `Billed Duration`. It sits above the duration percentiles when cold starts are in the sample, because current Lambda billing includes Init Duration in `Billed Duration`. Cost uses `BILLED`, not the p50.

The same report as JSON:

```bash
lambdatune examples/reports.log --json
```

`--fail-on` is for CI. On the sample set, over-provisioned and under-provisioned groups are both present, so this exits 1 after printing the table:

```bash
lambdatune examples/reports.log examples/cloudwatch-billing.json examples/healthcheck.jsonl --fail-on any
# stderr: lambdatune: failing because a group is over-provisioned and under-provisioned
```

## What the columns mean

Rows are grouped by function name, architecture, and configured memory size. The same function at two memory sizes is two rows.

| Column | Meaning |
| --- | --- |
| COLD | Share of REPORT lines that include `Init Duration`. SnapStart `Restore Duration` is not a cold start. |
| P50 P95 P99 | Linear percentiles of handler `Duration`, in milliseconds. |
| BILLED | Mean `Billed Duration`, in milliseconds. This is the duration the cost uses. |
| PEAK | Highest `Max Memory Used` in the group. Lambda already reports a high-water mark for the execution environment. |
| HEADROOM | `(Memory Size - PEAK) / Memory Size`. |
| STATUS | `over` if headroom is above 50%. `under` if headroom is below 10%. Otherwise `ok`. The 50% and 10% boundaries stay `ok`. |
| SUGGEST | Smallest memory size in 128–10240 MB (1 MB steps) that leaves about 20% unused above PEAK: `ceil(PEAK / 0.80)`. A `*` means that target was clamped to 128 or 10240. |
| $/1M | Example list price of one million invocations. |
| DELTA | Suggested price minus current price. Negative means the suggestion is cheaper. |

Giving a function more memory also gives it more CPU. A real duration change can erase the delta, or reverse it. The delta assumes billed duration stays constant. It is not a measurement at the new size.

## Cost

Cost per invocation is:

```text
(memory MB / 1024) * (mean Billed Duration ms / 1000) * price per GB-second
+ request price / 1,000,000
```

`$/1M` is that figure times one million. The free tier is not subtracted. Later duration tiers, other regions, discounts, and Savings Plans are not applied.

On and after 2025-08-01, `Billed Duration` includes Init Duration, so lambdatune does not add `Init Duration` again. For older ZIP managed-runtime logs, where INIT was omitted from `Billed Duration`, pass `--add-init-duration`.

The built-in table is an **example** of us-east-1 first-tier on-demand list prices ($0.0000166667 per GB-second on x86_64, $0.0000133334 on arm64, $0.20 per million requests). Verify every number at <https://aws.amazon.com/lambda/pricing/> before you rely on it. Copy `examples/pricing.example.json`, edit it, set `"example": false` once the figures are yours, and pass `--pricing`:

```bash
lambdatune report.log --pricing my-prices.json --arch arm64
```

Both `x86_64` and `arm64` are required. `x86`, `amd64`, `aarch64`, and `graviton` are accepted as aliases. REPORT lines do not record architecture, so the price defaults to x86_64 unless the file says otherwise or you pass `--arch`.

## Input

Pass files, pass `-`, or pass nothing to read stdin. Text and JSON can be mixed across arguments.

```bash
lambdatune report.log
lambdatune --function orders-api --arch arm64 < report.log
```

Accepted shapes:

- Plain-text REPORT lines, including `aws logs tail` prefixes and a REPORT that wraps onto the next line before `Max Memory Used` or `Init Duration`.
- A CloudWatch Logs subscription payload (`logGroup` + `logEvents`).
- `FilterLogEvents` / `GetLogEvents` JSON (`events`).
- Logs Insights exports (`@message` and `@log`) and `GetQueryResults` (`results`).
- JSONL and back-to-back JSON values.
- A Lambda JSON `platform.report` record, including when that JSON is the CloudWatch `message` string.

Name a function with `--function`, a log group (`/aws/lambda/name` or the Insights `account:log-group` form), a function ARN, or a directive line in a text file:

```text
# function: orders-api
# architecture: arm64
```

`# lambdatune function=orders-api arch=arm64` works too. A name found in the file wins over `--function`.

## Exit codes

| Code | When |
| --- | --- |
| 0 | The report was printed, and `--fail-on` did not match. |
| 1 | `--fail-on over`, `under`, or `any` matched at least one group. The report is still printed. |
| 2 | The input could not be read, the architecture or price table is invalid, or no REPORT line was found. |

## Development

```bash
pip install -e ".[dev]"
pytest
```

GitHub Actions runs the tests on Python 3.9, 3.10, 3.11, and 3.12.

## License

MIT. See [LICENSE](LICENSE).
