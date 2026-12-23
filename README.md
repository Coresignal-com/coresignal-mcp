# Coresignal MCP v2

The official [Model Context Protocol](https://modelcontextprotocol.io) server for [Coresignal](https://coresignal.com) — bring fresh B2B data on **923M+ employees**, **72M+ companies**, and **655M+ job postings** straight into your AI assistant.

```bash
https://mcp.coresignal.com/mcp/v2
```

Search in plain natural language, pull full records, enrich contacts with verified emails, and export large result sets as downloadable files — all from Claude, Cursor, Codex, VS Code, or any other MCP-compatible client.

---

## Features

- **Two ways to connect** — sign in with your Coresignal dashboard account (OAuth 2.1), or send your Coresignal API key from agents and platforms that can't open a browser.
- **Natural-language search** with match evidence in every result row, so you can see *why* each record matched.
- **Cost transparency** — every response reports `credits_consumed`, and expensive calls ask for confirmation before spending.
- **Field discovery** — `entity_fields` finds the right field names by keyword, free, without loading the full 300+ field vocabulary into context.
- **File downloads** — large result sets are stored server-side and returned as a download link instead of flooding the chat.
- **`artifact_read`** pages delivered files back into the conversation for free — works even in clients with no filesystem access.

## Prerequisites

- A [Coresignal account](https://dashboard.coresignal.com) with an active subscription (credits) and a team API key provisioned in the dashboard. No subscription yet? Start with the **7-day free trial** — it includes **2,000 credits**. See the [plan comparison](https://coresignal.com/pricing/#plan-comparison).

There are two ways to connect:

- **Sign-in (recommended for people).** On first connection, your client opens a browser window and you sign in to the Coresignal dashboard. The server finds your team's key after sign-in, so you have nothing to add to a config file.
- **API key.** Agents, scheduled jobs, and platforms that can't open a browser send the account's API key in a request header. See [Connect with an API key](#connect-with-an-api-key).

---

## Client setup

Each setup below starts with sign-in, the recommended way for people. Where an API key setup is listed, it follows under **With an API key**. To get and check your key first, see [Connect with an API key](#connect-with-an-api-key).

The API key setups are examples. If a setting has changed, check your client's own documentation.

<details>
<summary><b>Claude Desktop</b></summary>

Claude Desktop supports remote MCP servers natively via **Connectors**:

1. Open **Settings → Connectors → Add custom connector**.
2. Name: `Coresignal`, URL: `https://mcp.coresignal.com/mcp/v2`.
3. Click **Add**, then **Connect** — a browser window opens to sign in to your Coresignal dashboard account.

> **Important — enable file downloads:** Claude Desktop blocks downloads from domains it doesn't know. To download result files (large fetches are delivered as links), add `mcp.coresignal.com` to the **Domain allowlist** in Claude Desktop settings (on Team/Enterprise plans your admin manages this). Without it, download links from the server will be blocked — though you can always read the data back in-chat with the free `artifact_read` tool instead. See [File downloads](#file-downloads-and-the-domain-allowlist).

**With an API key:**

1. Open **Settings → Connectors → Add custom connector** and enter `https://mcp.coresignal.com/mcp/v2` as the URL.
2. For the sign-in method, choose the API key option.
3. Send the key as an `Authorization` header with the value `Bearer YOUR_CORESIGNAL_API_KEY`.

If there is no API key option, choose **No sign-in** and add the same `Authorization` header yourself. Include the word `Bearer`, because Claude doesn't add it for you.

</details>

<details>
<summary><b>Claude Code</b></summary>

```bash
claude mcp add --transport http coresignal https://mcp.coresignal.com/mcp/v2
```

Then inside a session run `/mcp`, select **coresignal**, and complete the browser sign-in. Re-run `/mcp` any time you need to re-authenticate.

**With an API key:** use the command in step 4 of [Connect with an API key](#connect-with-an-api-key).

</details>

<details>
<summary><b>Codex (OpenAI Codex CLI)</b></summary>

```bash
codex mcp add coresignal --url https://mcp.coresignal.com/mcp/v2
```

A browser window opens to sign in to your Coresignal dashboard account.

**With an API key:** add this to `~/.codex/config.toml`, and set `CORESIGNAL_API_KEY` in the environment that starts Codex:

```toml
[mcp_servers.coresignal]
url = "https://mcp.coresignal.com/mcp/v2"
bearer_token_env_var = "CORESIGNAL_API_KEY"
```

</details>

<details>
<summary><b>Cursor</b></summary>

Add to `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "coresignal": {
      "url": "https://mcp.coresignal.com/mcp/v2"
    }
  }
}
```

Cursor detects that the server requires authentication and shows a **Needs login** prompt — click it to complete the browser sign-in.

Cursor doesn't support connecting to Coresignal MCP with an API key, so connect by sign-in.

</details>

<details>
<summary><b>OpenCode</b></summary>

Add Coresignal MCP:

```bash
opencode mcp add coresignal --url https://mcp.coresignal.com/mcp/v2
```

Authenticate:

```bash
opencode mcp auth coresignal
```

A browser window opens to sign in to your Coresignal dashboard account.

</details>

<details>
<summary><b>Visual Studio Code</b></summary>

Run **MCP: Add Server** from the Command Palette, choose **HTTP**, and enter the URL — or add to `.vscode/mcp.json`:

```json
{
  "servers": {
    "coresignal": {
      "type": "http",
      "url": "https://mcp.coresignal.com/mcp/v2"
    }
  }
}
```

VS Code prompts you to authorize the server on first use and handles the OAuth flow in your browser.

</details>

<details>
<summary><b>Cline</b></summary>

Add to `~/.cline/data/settings/cline_mcp_settings.json`:

```json
{
  "mcpServers": {
    "coresignal": {
      "type": "streamableHttp",
      "url": "https://mcp.coresignal.com/mcp/v2",
      "disabled": false
    }
  }
}
```

Open Cline MCP interface:

```bash
cline mcp
```

From menu select **Authorize OAuth** and select **coresignal**. Cline will handle the OAuth flow in your browser.

</details>

---

## Connect with an API key

Sign-in is the recommended way for a person working in a chat or coding tool. An API key is for anything that runs without a person: server-side agents, scheduled jobs, CI, and platforms that call MCP servers for you.

The key is the one your account already uses for the Coresignal API. There is no separate MCP key to create. The tools, results, and credit costs are the same as with sign-in, and credits are charged to the account the key belongs to.

1. Copy your API key from the [Coresignal dashboard](https://dashboard.coresignal.com).
2. Put it in an environment variable so that you don't type it into each command:

   ```bash
   export CORESIGNAL_API_KEY="YOUR_CORESIGNAL_API_KEY"
   ```

3. Check that the server accepts it. This command prints `200` for an accepted key and `401` for a refused one:

   ```bash
   curl -s -o /dev/null -w "%{http_code}\n" -X POST https://mcp.coresignal.com/mcp/v2 \
     -H "Authorization: Bearer $CORESIGNAL_API_KEY" \
     -H "Accept: application/json, text/event-stream" \
     -H "Content-Type: application/json" \
     -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"key-check","version":"1"}}}'
   ```

4. Add the server to your client with one request header, `Authorization: Bearer YOUR_CORESIGNAL_API_KEY`. In Claude Code, for example:

   ```bash
   claude mcp add --transport http coresignal https://mcp.coresignal.com/mcp/v2 \
     --header "Authorization: Bearer $CORESIGNAL_API_KEY"
   ```

   This command saves the key in Claude Code's settings file on your machine, so don't share or commit that file. To keep the key out of that file, use the `.mcp.json` setup on the [Claude Code page](https://docs.coresignal.com/integrations/coresignal-mcp/claude-code) of the Coresignal MCP documentation, which reads the key from the environment variable.

Any client that supports Streamable HTTP and lets you set request headers can connect the same way. Cursor doesn't support connecting to Coresignal MCP with an API key, so connect Cursor by sign-in. Setup for other clients and platforms, such as the Claude API, the OpenAI Responses API, and Parallel, is in the [Coresignal MCP documentation](https://docs.coresignal.com/integrations/coresignal-mcp).

If the server answers `401`, check for a typo, for the word `Bearer` before the key, and that the environment variable is set where the client runs. If it answers `404`, check that the address ends in `/v2`.

### Security and spending

- **Treat the key like a password.** It is the same key that opens the Coresignal API for your account, and it doesn't expire on its own.
- **Keep it out of files and chats.** Store it in an environment variable or a secret store, and reference it from your configuration. Your client sends it in a request header, so the conversation never needs it.
- **Replace a leaked key in the dashboard.** The MCP server stops accepting the old key within about five minutes.
- **Prefer sign-in for people.** A sign-in token is valid for one hour and for this server only, and your client renews it for you. A shared key can't tell its users apart.
- **Tell an unattended agent how much to fetch.** An agent that runs on its own has no one to confirm a large request. Say how many records you want in the task, for example, "fetch at most 50 companies." One `entity_fetch` call can collect up to 1,000 records, and each record found is charged.
- **Use the same key to pick up earlier results.** A `cache_id` and any delivered files belong to the key that created them. You can't open them from a sign-in session.

---

## File downloads and the domain allowlist

Large results (and any call with `delivery="url"`) are not dumped into the chat to save LLM input tokens. Instead the server stores the rows as a file and returns a **signed HTTPS download link** that expires after **1 hour**:

```json
{
  "delivery": "url",
  "url": "https://mcp.coresignal.com/mcp/v2/artifacts/…?exp=…&sig=…",
  "artifact_name": "employee_fetch-baf941dd4f8c4dfe.jsonl",
  "count": 500,
  "credits_consumed": 10000
}
```

From here, the agent gets at the data in one of three ways:

1. **The agent downloads the file itself** — in clients with shell access, the agent will typically `curl` the link to disk and analyze the file locally with `grep`/`jq`/pandas.
2. **The agent reads it back in-chat** — in clients with no shell and no filesystem, the agent calls `artifact_read(artifact_name, offset, limit)` instead, paging through the file in slices over the MCP session. This is **free** and works everywhere, so nothing floods the chat.
3. **You download it manually** — if the agent itself isn't allowed to fetch the link (domain not allowlisted, sandbox without network access), click the link, save the file, and tell the agent where it is: *"I've downloaded the file to ~/Downloads/employee_fetch-….jsonl — analyze it from there."* Works in any client that can read local files.

> **Prefer the download when your client supports it.** `artifact_read` is free in Coresignal credits, but not in LLM tokens: every page it returns becomes part of the conversation and is re-billed as input tokens on each subsequent turn. Each page is also trimmed to a fixed token budget — a full employee record runs to several thousand tokens, so a single page carries only a handful of full records regardless of the `limit` you ask for. Reading a large file that way takes hundreds of calls and can exhaust the context window before you reach the end. A downloaded file costs essentially no tokens — the assistant can filter thousands of rows locally with `grep`/`jq` and surface only the answer. That's why it pays to get downloads working up front (domain allowlist, sandbox network access) and keep `artifact_read` for clients that can't download or for eyeballing a few rows.

**If downloads are blocked, nothing is lost:** the records are already stored and paid for — read them with `artifact_read`. Never re-run a fetch to "recover" a file; that bills every record a second time.

---

## Tools

| Tool | What it does | Cost |
| --- | --- | --- |
| `entity_search` | Natural-language search over employees, companies, or jobs | 20 credits per search (flat) |
| `entity_fields` | Keyword search over an entity's ~300 field names | Free |
| `entity_fetch` | Pull full (JSONL) or projected records, by search handle or by id | 20 credits per employee/company record, 1 per job record |
| `email_enrich` | Verified business emails for employee ids (CSV) | 10 credits per email **found** (misses are free) |
| `artifact_read` | Page rows back out of a delivered file | Free |

### `entity_search`

Searches `employee`, `company`, or `job` records with a plain-language query:

> *"Senior Python developers at fintech companies in France"*

Every call costs a flat **20 credits** and returns:

- `total_count` — the exact number of records the query matched,
- up to 20 preview rows (`limit=0` returns just the count), each showing the fields the query matched on — the *evidence* for why each result is there,
- a `cache_id` — a 1-hour handle to the search that **saves credits and time**: pass it to `entity_fetch` and the matched records are collected straight away — no need to re-run (and re-pay for) the search, and resolving the `cache_id` itself is free. Record ids stay server-side, so nothing bulky ever passes through the conversation.

### `entity_fields`

Free, instant lookup of field names by meaning — `"salary"` finds the compensation fields, `"current job title and seniority"` finds `active_experience_title`, `experience.position_title`, etc. Use it to build the `fields` list for a custom-scope fetch without ever loading the full field vocabulary into context.

### `entity_fetch`

Collects records — either up to 20 hand-picked ids from search results, or up to **1,000 records per call** via a `cache_id`. Billing is per record found: **20 credits** for employees/companies, **1** for jobs.

### `email_enrich`

Verified, deliverable business emails for up to 1,000 employee ids — **10 credits per email found**; not-found ids are free. Emails aren't available for employees in the European Economic Area and the United Kingdom.

### `artifact_read`

Reads a delivered file back over the authenticated MCP session, a page at a time — **free**, since the records were billed when they were fetched. This is what makes file delivery work everywhere, including chat clients that can't open a link or touch a filesystem.

---

## Example prompts

### Market scan

> *"Find B2B SaaS companies in the Nordics with 50–200 employees that raised funding in the last two years."*

### Build a lead list with verified emails

> *"Search for heads of data at US companies with 500+ employees. Fetch 20 full profiles to a file with verified emails."*

### Deep-dive a single company

> *"Pull the full record for example.com — funding rounds, headcount growth, and current job openings."*

---

## Agent skills

Ready-made skills for Claude that run common jobs on this MCP: find candidates from a job description, find your ICP and
its decision-makers, look-alike companies, match and enrich your own list, job-market analysis, and more. They are in
[`skills/`](skills/), one folder per skill.

---

## Credits and billing

| Action | Credits |
|---|---|
| `entity_search` (any `limit`, including 0) | 20 per search |
| `entity_fetch` — employee or company | 20 per record found |
| `entity_fetch` — job | 1 per record found |
| `email_enrich` | 10 per email found; misses free |
| `entity_fields`, `artifact_read` | Free |

Every response includes `credits_consumed` — the actual billed amount, so a discrepancy (sent 1,000 ids, billed for 950 records) tells you exactly how many ids weren't found. Fetches confirm field scope with you first, and a fetch that can't be delivered fails *before* any credits are spent.

Credits are drawn from your team's Coresignal subscription — manage keys and billing in the [dashboard](https://dashboard.coresignal.com). New to Coresignal? The **7-day free trial comes with 2,000 credits** — that's 100 searches, or 100 employee/company records, or a mix — see the [plan comparison](https://coresignal.com/pricing/#plan-comparison).

## Links

- [Coresignal](https://coresignal.com) — data coverage, plans, and pricing
- [Coresignal dashboard](https://dashboard.coresignal.com) — account, team, API keys, credits
- [API documentation](https://docs.coresignal.com/api) — the underlying data APIs
