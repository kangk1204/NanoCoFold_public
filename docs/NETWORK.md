# Network access and diagnostics

Configure the account running the installer and the analysis server. Restart the server after changing its environment. Keep proxy passwords, tokens, private hostnames and sequences out of screenshots and support requests.

## Routes and certificates

Use the HTTPS proxy and bypass list approved by your administrator. Replace the example host and port. Include only approved exceptions in the bypass list.

```sh
export HTTPS_PROXY=http://proxy.example.org:8080
export NO_PROXY=localhost,127.0.0.1,::1
```

The public MSA client uses HTTP CONNECT to the fixed HTTPS destination with certificate validation. It honors HTTPS proxy settings, then falls back to ALL_PROXY. An unsupported proxy scheme such as SOCKS or an HTTPS proxy URL stops the request. Basic proxy credentials travel to the proxy over the HTTP connection. Use only a trusted, protected route. Ask IT for a managed proxy configuration. Other tools can have separate proxy and trust settings.

If curl works but uv reports `invalid peer certificate: UnknownIssuer`, have IT verify the system clock and install the approved CA chain in the system trust store. Then set `export UV_SYSTEM_CERTS=true` before retrying the same install command. Keep certificate and hostname checks enabled. HTTP 407 requires proxy authentication. HTTP 403 can indicate an access policy. A timeout alone cannot establish a firewall block.

For a controlled bootstrap, provision a trusted uv 0.12.13 on PATH. Otherwise the installer may fetch a versioned shell script. Set `NANOCOFOLD_UV_INSTALLER_SHA256` to a 64-digit hexadecimal SHA-256 obtained separately from your administrator to verify that script before execution. Without it the script has no pinned hash. This check covers the script only. It does not authenticate an existing binary or subsequent downloads.

## HTTPS destinations

Allow outbound HTTPS on port 443 for the selected functions. The list is based on repository URLs. Redirects, CDNs, mirrors, OS packages and custom indexes can require additional destinations. Confirm them with IT from local access logs.

| Function | Initial hosts |
| --- | --- |
| Model downloads in `nanocofold/_data/model-assets.json` | `chaiassets.com`, `github.com`, `huggingface.co`, `s3.us-west-2.amazonaws.com`, `storage.googleapis.com` |
| Bootstrap and common package sources | `astral.sh`, `github.com`, `pypi.org`, `files.pythonhosted.org`, `download.pytorch.org` |
| Additional profile assets and dependencies | `data.dgl.ai`, `eddylab.org`, `files.ipd.uw.edu`, `zenodo.org` |
| Structure files and metadata | `files.rcsb.org`, `data.rcsb.org` |
| UniProt lookup | `rest.uniprot.org` |
| Optional public MSA | `api.colabfold.com` |

## Recovery

Public MSA sends the exact queries externally. Use only with authorization. For private data use an approved offline cache or a local workflow.

- After a confirmed failure before submission, fix the connection and retry. A damaged result download can resume using the existing ticket.
- If submission is uncertain, duplicate POSTs stay blocked. Preserve the receipt and cache. Have the operator confirm the outcome with the provider before considering resubmission. Changing caches or deleting receipts risks duplicates. Older logs may show only the uncertainty, without the cause.
- Use the job support summary. For a saved installation log, run `python3 -B nanocofold/network_support.py --log /path/to/install.log` from the checkout. This examines the final 128 KiB offline and saves a local text report in the current directory. Review it before sharing. Keep raw logs and receipts private.

## When a job stalls

Open the job and save its diagnostic summary as `NanoCoFold_support_*.txt`. Tab events cover the last 30 minutes and may involve other jobs. Personal installations can also run `python3 -B nanocofold/network_support.py` in the installation directory to print and save summaries of the five latest personal jobs. On shared servers, use your own account. Share only the summary, keeping raw logs, sign-in links and credentials private.

Each worker automatically saves a private `network-*.log` in the job folder per attempt when an instrumented request fails. It retains the first and latest 63 failures, their UTC times, services, operations, error codes, durations and the total count. The summary shows the first and up to three recent errors. When unavailable, the worker log fallback covers its last 128 KiB. Requests that never reached the server, third-party processes and bootstrap failures may require separate evidence.

On the hosted Jobs page, expand **Execution log** to see the first recorded network error and total count for the current attempt. These stay at the top as the log grows. Resuming starts a separate attempt.

## Delays on a shared server

- Save the diagnostic summary before refreshing. Compare the request time with the last queue update. `QUEUE_STALE` means no successful update was found in the past 60 seconds. GPU details reflect the last observation.
- Short environment checks have separate 10-minute limits for queueing and execution. While the service is running, an independent monitor expires overdue queued checks when the scheduler stalls. These limits do not apply to analyses.
- After an explicit public MSA rejection (HTTP 429), retry after the UTC time in the log. Four consecutive rejections require at least one hour or the longer provider delay. Never repeat a submission with an uncertain outcome.
- Give IT the timestamp and error code for certificate errors such as `TLS_CERT` or refused connections (`REFUSED`). Keep certificate verification enabled.
