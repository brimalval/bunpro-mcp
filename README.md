# Bunpro MCP

## Overview
A personal, read-only **review companion** for [Bunpro](https://bunpro.jp). While you're doing reviews, it finds the card you're looking at and gives an AI everything it needs to explain it:

- **Bunpro's own answer data**: accepted answers, answers that aren't what the card wants, and wrong answers, each with Bunpro's explanation. Good for "why 黒 and not 黒い?" and "would my answer also work?"
- **Grammar in the sentence**: every grammar point the sentence uses, linked to Bunpro's write-up, whether or not the card is testing it.
- **WaniKani mnemonics** for the vocab word and its kanji (optional; respects your WaniKani subscription level).

It never writes to Bunpro or WaniKani. Bunpro is still where the SRS happens.

The server runs on FastAPI/uvicorn and serves MCP over streamable HTTP at `/mcp`.

This is a personal learning project, built to explore how MCP servers work and to help with Japanese study. It is not affiliated with Bunpro or WaniKani, and it uses Bunpro's unofficial frontend API, which can change without notice.

## Requirements
- Python 3.14 or later (matching Bunpro MCP dependencies)
- Astral's `uv` CLI. Install it via `pip install uv` or follow https://github.com/astral-sh/uv, then run `uv sync` from the repo root before starting the server.

## Setup
1. Copy `.env.example` to `.env` and supply your Bunpro frontend API token (`BUNPRO_FRONTEND_API_TOKEN=` line). This is the value of the `frontend_api_token` cookie on bunpro.jp while you're logged in (DevTools → Application → Cookies → `https://bunpro.jp`), not an API key from Bunpro's settings page. Treat the token like any other secret; do not commit it.
2. If requests arrive through HTTP, the server first reads Bunpro's `frontend_api_token` cookie and uses that token for outbound Bunpro API calls.
3. For local runs without that cookie, the server falls back to `BUNPRO_FRONTEND_API_TOKEN`, then to legacy `BUNPRO_JWT`.

## Environment variables
- `BUNPRO_FRONTEND_API_TOKEN` (preferred): Bunpro frontend API token used by every tool when no request cookie is present.
- `BUNPRO_JWT` (legacy alias): backward-compatible fallback for `BUNPRO_FRONTEND_API_TOKEN`.
- `WANIKANI_API_TOKEN` (optional): a WaniKani personal access token for `lookup_wanikani`. Create it at wanikani.com → Settings → API Tokens and leave every permission box unticked (read-only is enough). Free accounts only get content up to level 3; higher-level subjects come back as `locked`.
- `BUNPRO_COMPANION_SECRET` (optional): shared secret for the browser extension bridge (`/companion/*`). If unset, the bridge is disabled.
- `BUNPRO_CHAT_MODEL` (optional): model for the in-browser chat (passed to `claude --model`). Defaults to Claude Code's default.
- `BUNPRO_CLAUDE_BIN` (optional): path to the `claude` executable, if it isn't on the server's `PATH`.
- `BUNPRO_API_BASE_URL` (optional): override the Bunpro API root (defaults to built-in client value).
- `BUNPRO_HOST` (optional): host the server listens on (defaults to `127.0.0.1`).
- `BUNPRO_PORT` (optional): port the server listens on (defaults to `8000`).
- `BUNPRO_STREAM_PATH` (optional): MCP stream path (defaults to `/mcp`).

## Running the server
From the repo root, run the FastAPI app with the frontend API token on the same line so the server picks it up immediately. `uv run` reuses the environment that `uv sync` prepared for this repo.

```
BUNPRO_FRONTEND_API_TOKEN=your_frontend_api_token_here uv run server.py
```

## Using Claude Code (MCP client)
Start the server, then register it once:

```bash
uv run --env-file .env server.py
claude mcp add --transport http bunpro http://127.0.0.1:8000/mcp
```

## Review companion usage
Mid-review, ask about the card in plain language and include some text from it:

```
I'm reviewing 僕の好きな色は＿＿です。 Why くろ and not くろい?
Explain the grammar in 涼しくなってから、スポーツをしたい
Help me remember 折れる
```

Main tools:
- `get_current_card()`: the card on screen right now, via the browser extension (below). Returns your typed answer, a check of that answer against Bunpro's lists (`accepted` / `not_wanted` / `wrong` / `unlisted`, with Bunpro's explanation), and any word you picked. Without the extension it returns `bridge_active: false`.
- `find_review_card(query, limit=5, refresh=False)`: matches a sentence fragment, answer word, title or English text against every card in the current session (unanswered and just answered). It sets `ambiguous` when the top matches are close.
- `get_card_context(card_id)`: the full card. Includes the sentence (with the blank, filled in, and translated), the hint, `accepted_answers`, `not_wanted_answers`, `wrong_answers`, the target vocab or grammar, `grammar_ids` and SRS stats.
- `get_grammar_point(id_or_slug)`: Bunpro's explanation for a grammar point. Pass it an id from `grammar_ids`.
- `lookup_wanikani(word)`: WaniKani meanings, readings, mnemonics and radicals for the word and its kanji.
- Prompt `explain_card(question)`: runs the whole workflow (find → confirm → context → explain).

The other tools (stats, JLPT progress, SRS forecast, reading passages, vocab search) are still available, but you don't need them to explain a card.

## Browser extension (optional)
`extension/` is a Manifest V3 extension for Chromium browsers (Brave, Chrome, Edge). On bunpro.jp/reviews it:

- **Tracks the current card automatically.** It reads Bunpro's quiz state (the card on screen, what you typed, whether it was correct) and sends it to the local server, so `get_current_card` knows exactly what you're looking at. You don't need to paste anything.
- **Has a word picker.** Press **Alt+Shift+P** or click the "Pick word" pill in the bottom-left corner, hover a word (it's highlighted), then click it. If you already have text selected, the shortcut sends the selection instead. Esc cancels.

- **Has a chat panel.** Click the extension's toolbar icon or press **Alt+Shift+K** to open the chat in the browser's side panel. It knows the card on screen, what you typed, and any word you picked. The quick buttons cover the common questions ("Explain this card", "Why was I wrong?", "Help me remember", "Explain the grammar"). **New** starts a fresh conversation.

You can also ask in Claude Code instead, e.g. "explain this" or "why was my answer wrong?".

**How the chat works:** the panel sends your message to the local server, which runs Claude Code in headless mode (`claude -p`) on your own Claude login, so no API key is needed. The reply streams back as it's written. Claude Code runs locked down: it can use only the bunpro tools (no shell, no file access), ignores your personal Claude Code settings and hooks, and runs in `~/.cache/bunpro-mcp/chat` so it doesn't pick up any project files. Follow-up messages continue the same conversation. Replies count toward your Claude plan's usage. In Chromium the chat opens in the side panel; browsers without one get a pop-out window. The panel is a plain page, so a Firefox sidebar can reuse it later.

Setup:
1. Set `BUNPRO_COMPANION_SECRET` in `.env` to a long random string and restart the server.
2. Open `brave://extensions` (or `chrome://extensions`), turn on **Developer mode**, click **Load unpacked**, and choose the `extension/` folder. From WSL that's `\\wsl.localhost\<distro>\<path-to-repo>\extension`. If the browser won't load from that path, copy the folder to a Windows directory and load it from there.
3. Open the extension's settings (the ⚙ button in the chat panel, or right-click the toolbar icon → Options). Leave the server URL as `http://127.0.0.1:8000`, paste the secret, then click **Test connection**.

The pill's dot is green when reports reach the server and red when they don't. Hover it to see why. The extension only talks to `127.0.0.1`/`localhost`, sends nothing anywhere else, and the server keeps only the latest state, in memory.

## Using OpenCode (MCP client)
[OpenCode](https://opencode.ai) can connect to this server as an MCP client. The server runs at `http://127.0.0.1:8000/mcp` by default.

### Setup
1. Install OpenCode (see [OpenCode docs](https://opencode.ai/docs))
2. Use `.env.example` to create a `.env` file with your Bunpro API token
3. Start the MCP server:
   ```bash
   uv run --env-file .env server.py
   ```
4. Configure OpenCode to connect to the server. Add to your `opencode.jsonc`:
   ```jsonc
   {
     "mcpServers": {
       "bunpro": {
         "url": "http://127.0.0.1:8000/mcp"
       }
     }
   }
   ```
5. Run `opencode` and start chatting with access to Bunpro tools

### Optional: Bunpro Tutor Agent
This repo includes a pre-configured agent at `.opencode/agent/bunpro-tutor.md` that provides Japanese tutoring assistance. To use it:
1. Ensure the `.opencode/` directory is in your project
2. In OpenCode, switch to the **bunpro-tutor** agent
3. Ask questions about your Japanese study progress

Example prompt:
```
I'm currently reviewing. Why is 行きませんか used instead of 行きましょうか here?
```

## Inspecting tools with MCP Inspector
Use the bundled MCP Inspector to list and invoke tools while the server is running:

```
BUNPRO_FRONTEND_API_TOKEN=your_frontend_api_token_here uv run mcp dev server.py
```

With the inspector running you can explore the registered tools, view their signatures, and pass arguments interactively from the UI.

## Calling tools from Python
Every tool is a plain async function, so you can call it directly for debugging:

```bash
uv run --env-file .env python -c 'import asyncio; from src.tools.companion import find_review_card; print(asyncio.run(find_review_card("好きな色は")))'
```

## Tests
```bash
uv run pytest
```
`tests/fixtures/quiz_index.json` is a trimmed real `quiz_index` payload. It's used to test card parsing and matching.
