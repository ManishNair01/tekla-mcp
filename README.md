

https://github.com/user-attachments/assets/718d7041-eb92-4885-81da-42b7518c0cf5

*The demo video above shows the basic functionality. The [Tools](#tools) section lists everything the server can do.*

# Tekla MCP Server

Enables the utilization of an AI agent to read and edit a Tekla Structures model with a plain language prompt, through the Model Context Protocol (MCP)

## Tools

| Tool | What it does |
|---|---|
| `ping` | Checks that the server is running |
| `get_model_info` | Name and folder of the open model |
| `list_parts` | Finds parts by name or profile |
| `create_beam` | Previews a beam, then creates it once confirmed |
| `export_csv` | Saves a parts list with weights |

Another 34 tools cover the wider modelling workflow:

| Group | Tools |
|---|---|
| Select and view | `select_elements_by_filter`, `select_elements_by_filter_name`, `select_elements_by_guid`, `select_elements_assemblies_or_main_parts`, `zoom_to_selection`, `show_only_selected`, `draw_elements_labels` |
| Properties | `get_elements_properties`, `get_all_elements_udas`, `set_elements_udas` |
| Create | `read_drawing_geometry`, `import_drawing_to_grid`, `create_steel_members`, `create_plates`, `create_connection`, `put_components`, `remove_components` |
| Edit | `modify_elements`, `move_elements`, `copy_elements`, `mirror_elements`, `delete_elements`, `cut_elements_with_zero_class_parts`, `convert_cut_parts_to_real_parts` |
| Number and draw | `run_numbering`, `list_drawings`, `create_drawings`, `add_report_to_drawing`, `print_drawings` |
| Export and report | `export_to_csv`, `export_to_xlsx`, `export_to_step`, `export_to_ifc`, `generate_reports` |

Many of these change the model, so try them on a practice model first.

## How it works

AI client → `server.py` (MCP Python SDK) → Tekla Open API (.NET, through pythonnet)

`server.py` holds the first five tools and `tools.py` the other 34. `remote.py` is the HTTP mode and `oauth.py` its sign-in. `connection.py` reconnects after Tekla is restarted. `manifest.json` describes the Claude Desktop extension. `tekla_model.py` and `operations.py` do their Tekla work, with `drawings.py`, `printing.py`, `exporters.py` and `reports.py` for documents. `cad_reader.py` reads DWG and DXF files with [ACadSharp](https://github.com/DomCR/ACadSharp) (MIT licence, in `vendor/`), and `drawing_import.py` turns their plan views into grids and members.

## Setup

Needs Windows, Tekla Structures 2026, [uv](https://docs.astral.sh/uv/) and Python 3.11 or newer. Open a model in Tekla, then from this folder:

```
uv sync
claude mcp add tekla-mcp --scope user -- uv run --directory <full path to this folder> server.py
```

If Tekla is installed elsewhere, change `TEKLA_BIN` in `server.py`.

## Apps on the same PC

These start `server.py` themselves, so they need no key, tunnel or web server. Claude Code is covered under [Setup](#setup).

**Claude Desktop, as an extension.** No config file to edit. [Download `tekla-mcp.mcpb`](https://github.com/ManishNair01/tekla-mcp/releases/download/v0.1.1/tekla-mcp.mcpb) (an early release, see [its notes](https://github.com/ManishNair01/tekla-mcp/releases/tag/v0.1.1)), then double-click it, or in Claude Desktop open **Settings** → **Extensions** → **Advanced settings** → **Install Extension…** and pick the file. Newer versions reach Extensions through **Settings** → **Desktop app** → **Manage**. The only setting is the Tekla `bin` folder, which is filled in for a standard install. Claude Desktop sets up Python and the packages itself.

To build the file from this folder (needs [Node.js](https://nodejs.org/)):

```
npx @anthropic-ai/mcpb pack . dist/tekla-mcp.mcpb
```

**Claude Desktop, by hand.** Instead of the extension, open **Settings** → **Developer** → **Edit Config**, add this, then quit and reopen the app:

```json
{"mcpServers": {"tekla": {"command": "uv", "args": ["run", "--directory", "C:\\path\\to\\tekla-mcp", "server.py"]}}}
```

**OpenAI Codex.** Add this to `~/.codex/config.toml`:

```toml
[mcp_servers.tekla]
command = "uv"
args = ["run", "--directory", 'C:\path\to\tekla-mcp', "server.py"]
```

**Google Antigravity** (app, IDE or CLI):

```
agy mcp add tekla -- uv run --directory C:\path\to\tekla-mcp server.py
```

Only the Claude Code setup has been tried inside its app. The extension has been built and run outside Claude Desktop, but not installed in it. The others follow each vendor's documentation.

## Remote use

Web apps such as claude.ai, ChatGPT and the Gemini app cannot start a program on your PC. For those, the server runs over HTTP (Streamable HTTP), protected by an access key.

**Anyone who has the key can change and delete parts in your open model.** Keep it private, and stop the server when you are done.

1. Make a key, once:

   ```
   uv run python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

2. Start an HTTPS tunnel or reverse proxy that forwards to port 8000, and note its host name. For a quick test with Cloudflare Tunnel: `cloudflared tunnel --url http://localhost:8000`

3. In PowerShell, start the server with your key and that host name:

   ```
   $env:TEKLA_MCP_KEY = "<your key>"
   uv run server.py --http --public-host <host name>
   ```

The address to give your AI app is `https://<host name>/mcp`.

The server itself listens on your PC only; the tunnel or proxy supplies HTTPS. Tekla still has to be running with a model open, and exports and drawings are saved on that PC. Over HTTP, `create_steel_members` does not take `members_file`, and the drawing tools cannot be given a file path.

### Signing in

An app can get in two ways:

- **Sign in (OAuth).** The app opens a page on your server, you type the key there, and the app receives its own tokens. It never sees the key. Tokens renew for up to 30 days at a time; changing the key ends all of them.
- **Send the key.** An app that lets you set a request header can send `X-API-Key`, or `Authorization: Bearer <key>`.

Sign-ins are only returned to claude.ai, claude.com, chatgpt.com, antigravity.google and your own PC. If another app is refused, the server window names its site; add it with `--allow-redirect <site>` only if you recognise it.

A quick tunnel gets a new address each time it starts, so you would have to add the connector again. Use a tunnel with a fixed address for regular use.

### Claude (web, desktop and mobile)

Add a custom connector with the address above and sign in when asked. Custom connectors are [available on every plan](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp); Free allows one.

### ChatGPT

In ChatGPT on the web, add a custom MCP server with the address above and choose **OAuth**. OpenAI's [help article](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt) offers this to Business, Enterprise and Edu workspaces, so your plan may not have it.

### Gemini app

At gemini.google.com, open **Settings** → **Connected Apps**, add a custom app and enter the address. [Google requires](https://support.google.com/gemini/answer/17209137) you to be 18 or over, in the US, on a personal account, with History on. Google does not publish the site it returns to after sign-in, so expect to need `--allow-redirect`.

Elsewhere, use Antigravity on the same PC.

The claude.ai connector has been tried, with read-only calls; ChatGPT and the Gemini app have not. Plans and menus are as of December 2026.

### Microsoft Copilot Studio

In your agent, open **Tools**, then **Add a tool** → **New tool** → **Model Context Protocol**. Enter the address above, choose **API key** authentication of type **Header**, with the header name `X-API-Key`, then create a connection with your key. These steps follow [Microsoft's guide](https://learn.microsoft.com/en-us/microsoft-copilot-studio/mcp-add-existing-server-to-agent); they have not been tried with this server.

## Tests

`uv run pytest` runs the tests, using fakes in Tekla's place.

## Credits

The idea, and the names of a number of these tools, come from [YuriyKirillov/TeklaMCPServer](https://github.com/YuriyKirillov/TeklaMCPServer). Several tools were first built in [my fork](https://github.com/ManishNair01/TeklaMCPServer) of it. No code from the original is included here.

## Licence

Copyright (C) 2026 Manish Nair. Released under the [GNU General Public License v3](LICENSE).
