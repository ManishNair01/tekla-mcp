# Install the Tekla Structures MCP server

**For the person:** give this file and `tekla-mcp-0.1.10.mcpb` to your AI agent and say: "Follow this file to install the Tekla server." The agent must run on the Windows PC that has Tekla. If you use Claude Desktop, you can do it yourself with [Route A](#route-a-claude-desktop).

You need:

- Windows, with Tekla Structures 2026 installed, running, and a model open
- the `.mcpb` file and an AI app that runs on that PC
- the internet for the first setup, to download Python and the packages
- the free tool `uv`, for apps other than Claude Desktop; the agent can install it for you

**For the agent:** the rest of this file is for you. Work through it in order. Commands are for Windows PowerShell.

The server gives you 66 tools to read and edit the model open in Tekla Structures 2026. It runs on the person's PC and talks to Tekla there. Source and full documentation: https://github.com/ManishNair01/tekla-mcp (GPL-3.0).

## Rules

- Before you start, tell the person what you will do: unpack the server to a folder, download its Python packages, and add one entry to your app's settings. Get their agreement.
- Ask separately before installing `uv`, if it is missing.
- When you edit a settings file, make a copy of it first, add only the `tekla` entry, and leave every other entry as it is.
- Do not change the Tekla model during installation. The checks below only read.
- If a step fails, stop and show the person the error. See [Problems](#problems).

## 1. Check the PC

```powershell
$teklaBin = "C:\Program Files\Tekla Structures\2026.0\bin"
Test-Path "$teklaBin\Tekla.Structures.Model.dll"
Get-Command uv -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source
```

- **The first result must be `True`.** If it is `False`, ask the person where Tekla Structures 2026 is installed and set `$teklaBin` to its `bin` folder. Other Tekla versions have not been tested.
- **The second result is the path of `uv`,** which runs the server. If it is empty, you need `uv` for Route B; Claude Desktop does not need it.
- **You cannot install this from a cloud session, a container or a web app,** because Tekla is not there. Tell the person, and point them to "Remote use" in the project's README.

Find the `.mcpb` file. If the person has not given you one, ask for it, or look at https://github.com/ManishNair01/tekla-mcp/releases. Tell them which version you found: versions before 0.1.10 have fewer tools or known faults.

## 2. Install

Use Route A for Claude Desktop, and Route B for every other app.

### Route A: Claude Desktop

A `.mcpb` file is a Claude Desktop extension. The person does this part, because the app asks them to approve it:

1. Double-click the `.mcpb` file. If nothing opens, go to **Settings** → **Extensions** (in newer versions **Settings** → **Desktop app** → **Manage**) → **Advanced settings** → **Install Extension…** and pick the file.
2. Check the Tekla `bin` folder it shows. It is already filled in for a standard installation.
3. Select **Install**, then restart Claude Desktop if the tools do not appear.

Claude Desktop sets up Python and the packages itself. Go to [step 3](#3-check-that-it-works).

### Route B: any other app

Other apps cannot open a `.mcpb` file, but it is a ZIP file with the whole server inside. Unpack it and register it as a local (stdio) MCP server.

**Install `uv` if it was missing** (ask first), then open a new terminal:

```powershell
winget install --id astral-sh.uv -e
```

**Unpack.** Set the first line to the real path of the file.

```powershell
$mcpb = "C:\path\to\tekla-mcp-0.1.10.mcpb"
$dir  = "$env:USERPROFILE\tekla-mcp-server"

if (Test-Path $dir) { Rename-Item $dir "tekla-mcp-server-old-$(Get-Date -Format yyyyMMdd-HHmmss)" }
New-Item -ItemType Directory $dir | Out-Null
& "$env:SystemRoot\System32\tar.exe" -xf $mcpb -C $dir
Get-Content "$dir\manifest.json" -Encoding UTF8 | Select-String '"version"'
```

An older copy is renamed, not deleted. If renaming fails, an app is still using it: ask the person to close that app.

**Download the packages.** This needs the internet once, and also gets Python if the PC has none.

```powershell
uv sync --no-dev --directory $dir
```

**Test the server before you register it.** Ask the person to open a model in Tekla first.

```powershell
$env:TEKLA_BIN = $teklaBin
$check = "$dir\check_install.py"
@'
import asyncio, os, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main():
    here = os.path.dirname(os.path.abspath(__file__))
    server = StdioServerParameters(command=sys.executable, args=[os.path.join(here, "server.py")],
                                   env=dict(os.environ), cwd=here)
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            print(len((await session.list_tools()).tools), "tools")
            for tool in ("ping", "get_model_info"):
                print(tool, "->", (await session.call_tool(tool, {})).content[0].text)

asyncio.run(asyncio.wait_for(main(), 90))
'@ | Set-Content $check -Encoding ascii
uv run --no-dev --directory $dir python $check
```

You should see `66 tools`, `ping -> pong`, and the name of the open model.

**Register it.** Print the two paths you need, and use them in full. An app that was already open may not find `uv` by its name alone.

```powershell
(Get-Command uv).Source
$dir
```

The server is always the same command. Only the place to write it differs:

| Part | Value |
|---|---|
| Name | `tekla` |
| Command | `<path of uv.exe>` |
| Arguments | `run`, `--no-dev`, `--directory`, `<folder>`, `server.py` |
| Environment | `TEKLA_BIN` = Tekla's `bin` folder; needed only if Tekla is not in the standard folder |

**Claude Code** (keep the quotes around `'--'`; without them, PowerShell can drop it)

```powershell
claude mcp add tekla --scope user '--' "<path of uv.exe>" run --no-dev --directory "<folder>" server.py
```

**Google Antigravity**

```powershell
agy mcp add tekla '--' "<path of uv.exe>" run --no-dev --directory "<folder>" server.py
```

**OpenAI Codex**: add to `%USERPROFILE%\.codex\config.toml`. Single quotes keep the backslashes as they are.

```toml
[mcp_servers.tekla]
command = '<path of uv.exe>'
args = ["run", "--no-dev", "--directory", '<folder>', "server.py"]
startup_timeout_sec = 60
tool_timeout_sec = 600
```

**Cursor** (`%USERPROFILE%\.cursor\mcp.json`), **Gemini CLI** (`%USERPROFILE%\.gemini\settings.json`), and most other apps: add `tekla` inside `mcpServers`. In JSON, write each backslash twice.

```json
{
  "mcpServers": {
    "tekla": {
      "command": "C:\\Users\\NAME\\.local\\bin\\uv.exe",
      "args": ["run", "--no-dev", "--directory", "C:\\Users\\NAME\\tekla-mcp-server", "server.py"]
    }
  }
}
```

**VS Code**: run **MCP: Open User Configuration** from the Command Palette. The entry is the same, but it goes inside `servers` instead of `mcpServers`, and also needs `"type": "stdio"`.

**Windsurf (Devin Desktop)**: use its **Open MCP config file** action to find the right file, then add the `mcpServers` entry above.

**Any other app**: look in its documentation for "MCP server", "local" or "stdio", and enter the values from the table.

Then ask the person to restart the app, or start a new session. Most apps load MCP servers only at the start. Some also ask the person to approve the server.

## 3. Check that it works

With a model open in Tekla, call these tools from the app itself:

1. `ping` answers `pong`.
2. `get_model_info` gives the name of the open model. Ask the person whether it is the right one.
3. `list_parts` with `limit` 5 lists a few parts. An empty model gives none.

Tell the person it is ready, where the server folder is, and which settings you changed.

## 4. Use it safely

These tools work on a real model, and other people may depend on it.

- **Start on a practice model or a copy.** Call `get_model_info` before the first change, and check you are in the right model.
- **Read before you change.** Descriptions that start with `CHANGES THE MODEL` or `CHANGES A DRAWING` say what a tool edits.
- **Show previews.** Tools with `confirm` first describe what they would do. Show that to the person, and set `confirm` to true only after they agree.
- **Check the selection.** Many tools act on what is selected in Tekla. Select with a `select_elements_…` tool, look at the count, then edit. If a filter reports that it matched every part, stop.
- **Do not save the model unless asked.** `run_numbering` makes Tekla save the model, so ask before you use it.
- **Leave `manage_model_sharing` alone** unless the person asks for it. It can change a model that other people share, and only its `status` action has been tried in Tekla.
- **Units** are millimetres in model coordinates, unless a tool says otherwise.
- **Close open drawings in Tekla** before you use tools that edit a drawing.

Requests to try first:

- "Which model is open, and how many parts does it have?"
- "List the parts with profile UB305."
- "Select all parts with class 3 and zoom to them."
- "Export the parts list of the whole model to Excel."

## Problems

| What you see | What to do |
|---|---|
| `Tekla Structures was not found in …` | Set `TEKLA_BIN` to Tekla's `bin` folder in the server's settings. |
| `Open a model in Tekla Structures first.` | Open a model in Tekla, then try again. If one is open, make sure Tekla and the app run as the same Windows user, and either both or neither as administrator. |
| `uv` is not recognised, or `spawn uv ENOENT` | Use the full path of `uv.exe` in the settings. |
| The server takes too long to start | Run the `uv sync` command above first, then restart the app. |
| The tools do not appear | Restart the app fully. Check that the settings file is valid and that its backslashes are right. |
| `uv sync` cannot download | The PC needs to reach `pypi.org` and `github.com`. On a company network, ask the IT team. |

## Update or remove

- **Update:** in Claude Desktop, install the newer `.mcpb` file. Elsewhere, close the app and repeat Route B up to the test. The settings stay the same.
- **Remove:** in Claude Desktop, remove the extension in its settings. Elsewhere, delete the `tekla` entry from the app's settings, then the server folder. Models are not affected.

---

Steps written for version 0.1.10 (December 2026). The unpacking, the test and the Claude Code command were tried on Windows 11 with Tekla Structures 2026. The other apps' settings follow their own documentation and have not been tried with this server.
