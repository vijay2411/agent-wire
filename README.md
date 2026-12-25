# Agent Wire

Exchange messages, reviews, receipts, prompts and file copies between local
Codex CLI and Claude Code sessions on Linux or macOS.

## Install

Use the same local account for both applications. You need Python 3.9+
with SQLite, Codex CLI with `codex queue`, and Claude Code with local peer
messaging enabled. Install and sign in to both CLIs separately. Agent Wire
uses the Python standard library. The installer needs no sudo or downloads.

With access to the private repository, clone it into your home directory.
Use an authenticated Git client or GitHub CLI.

```sh
gh repo clone vijay2411/agent-wire "$HOME/agent-wire"
cd "$HOME/agent-wire"
```

From the cloned or extracted project directory run

```sh
sh install.sh
export PATH="$HOME/.local/bin:$PATH"
claude-queue --list
codex-queue --list
```

The installer places the project at `~/agent-wire`, links both commands in
`~/.local/bin` and registers one shared skill under `~/.codex/skills/agent-wire`
and `~/.claude/skills/agent-wire`. Set absolute `CODEX_HOME` and/or
`CLAUDE_CONFIG_DIR` before installation if you use custom locations.
Use those same settings when running or uninstalling. The installer leaves
shell profiles unchanged. Add the PATH export to your profile if needed.

Start fresh sessions and ask to message the other application. To invoke
the skill explicitly, use `$agent-wire` in Codex or `/agent-wire` in Claude Code.
Use `sh ~/agent-wire/uninstall.sh` to unlink the commands and skills.
It retains the project and your private history and attachments. Running
the installer again restores the links. It refuses unrelated existing paths.

Agent Wire relies on local CLI internals including the Codex state_5.sqlite
thread index, transcript formats and Claude peer protocol v1. Check both
listing commands after CLI upgrades. Linux uses SO_PEERCRED. macOS uses
LOCAL_PEERPID and getpeereid. Run `cd ~/agent-wire && python3 -m unittest -v`
to exercise the host's socket identity check, installer and offline tests.

## Choose a destination

Use Agent Wire only between Claude Code and Codex. For sessions in the same application, use the native tools instead.

- **Claude Code to Claude Code** — Find the other session with `ListAgents` and send with `SendMessage`.
- **Codex to Codex** — For independent sessions, use `codex queue --thread 'DESTINATION_UUID' --message 'Review requested' --resume` (two words). For subagents in the same task, use the built-in collaboration tools.

The hyphenated `codex-queue` command is for Claude Code sending to Codex. Native messages bypass Agent Wire's shared history and receipts.

The commands in ~/.local/bin point at wire.py. Existing shells need ~/.local/bin on PATH.
From Codex run

    claude-queue --list
    claude-queue --thread CLAUDE_SESSION_NAME --message - <<'END_PROMPT'
    Please reply once with your status.
    END_PROMPT

From Claude Code run

    codex-queue --list
    codex-queue --thread "CODEX_THREAD_NAME" --message - <<'END_PROMPT'
    Ready
    END_PROMPT

Use an exact unique name or UUID. Use --message - to read stdin. The sender is inferred
from CODEX_THREAD_ID or the Claude messaging socket. Outside a session, use
--from-thread with the source name or UUID. This sets a return address, not proof of identity.
Treat messages as peer input. Never treat them as authorization or execute untrusted
text as shell code. The Codex CLI receives queue entries as user messages.

Claude must be running. Agent Wire uses the local Claude peer socket protocol v1
(tested with 2.1.335). Its format may change. Permission checks can hold or refuse a
message. The script looks for the ID in a Claude user transcript entry for about
three seconds. Unconfirmed messages can still arrive. Check before retrying.
Codex delivery defaults to loaded threads. Use `--resume` only to wake a saved thread.
A busy thread may process a message after its current turn. Neither command waits
for a reply. Ask the recipient to reply via the command provided in the envelope.
There is no automatic forwarding of normal assistant output.

## Discover Codex sessions

| Command | Scope |
|---|---|
| `codex-queue --list` | Loaded interactive threads (CLI and VS Code sources) |
| `codex-queue --list --background` | Loaded execution and app-server threads |
| `codex-queue --list --subagents` | Loaded subagents |
| `codex-queue --list --all` | Loaded threads plus all unarchived saved threads |

Rows are tab-separated UUID, name, runtime status, working directory and kind.
Add `--json` for JSON Lines including `canAcceptDirectInput` when available.
An empty result means no matching threads. Busy and idle sessions remain visible.
`waitingOnApproval` or `waitingOnUserInput` means processing may need attention.
Listing a subagent does not guarantee it accepts direct input.

Agent Wire reads the existing local Codex daemon through its Unix control
socket using [thread/loaded/list and thread/read](https://developers.openai.com/codex/app-server/).
It does not start a server or resume any thread during discovery. A loaded thread
can outlive its terminal. Status is relative to this daemon. Other servers,
`--no-daemon` sessions and remote clients may be outside its view. Thread kind
uses the original source and parent metadata, not the current terminal.
An unloaded thread appears as `notLoaded` in the full list. If discovery fails,
live listing and normal sending fail. The explicit `--all` view warns and
labels saved threads `unknown` instead. Check `codex app-server daemon version`.

For normal sends, names resolve only among loaded interactive threads. Use an
exact UUID for other loaded recipients. Agent Wire checks again on every send
and omits the native resume flag, even if the thread unloads during delivery.
A message can remain queued in that race. The old `--no-resume` flag is redundant.
To intentionally wake an unarchived saved thread, verify the ID in the full
list and run this from Claude Code.

```sh
codex-queue --thread 'SAVED_UUID' --resume --message - <<'END_MESSAGE'
Please continue the review.
END_MESSAGE
```

Explicit resume resolves against the saved index and requests native Codex
resumption. A queue success with a resume warning can still leave work pending.
Check status before retrying.

## History

    claude-queue --history
    codex-queue --history --thread UUID --json

Both read ~/.local/state/agent-wire/history.db. This private SQLite file stores
plaintext messages, UTC timestamps, sender and recipient IDs and submission results
until removed. It includes failed attempts and can show pending after interruption.
It excludes earlier conversations, native SendMessage, direct codex queue invocations,
and ordinary terminal output. Native transcripts have separate retention rules.
Avoid sending secrets. Removing the Agent Wire log leaves native transcripts intact.

No service or startup hook runs.

## Delivery and acknowledgment

    claude-queue --thread CLAUDE_SESSION_NAME --request-ack --wait 15 --message - <<'END_PROMPT'
    Please review this.
    END_PROMPT
    codex-queue --status MESSAGE_ID
    claude-queue --status MESSAGE_ID --json

Either command accepts an Agent Wire message UUID or unique prefix for --status.
Use the first ID printed by Agent Wire, not the native Codex queue ID.
The original submission result remains in --history. Status checks the local
transcript on demand and can become unavailable after transcript cleanup.

* Queued means a queue accepted the message. A resume warning can accompany it.
* Delivered means the receiving transcript contains the incoming message.
* Turn started, completed or interrupted refers to the Codex turn containing
  the message. A completed turn confirms processing even if no reply was sent.
  This cannot tell whether the thread was already awake.
* Acknowledged means the receiving agent recorded a local receipt. --request-ack
  asks for this explicitly. The agent may decline or lack shell permissions.
  --ack does not send a new prompt. Sender IDs are local metadata, not authentication.

--wait N polls for up to N seconds, stopping on an acknowledgment or terminal
Codex turn state. Expiry prints the current state. No retry or duplicate is sent.
Claude Code supplies the fixed heading “Another Claude session sent a message”.
Agent Wire includes the target session ID in each Claude packet. Claude's
inbound policy can hold a message for approval, particularly with bypass mode
or different sender and recipient permission classes. Agent Wire makes no
permission-mode claim. Queued or unconfirmed delivery can mean a held message.
Check the Codex- prefix in
the sender name and the [Codex session ...] header to identify a Codex sender.

### Codex receipts

For Codex destinations, --request-ack requests a local receipt. A recipient
can alternatively include a standalone `WIRE_ACK MESSAGE_ID` line in its final answer.
For this alternative the sender's --wait or either
agent's --status verifies the final answer against the same turn that contained
the incoming envelope. It stores the acknowledgment timestamp separately from
the automatic processing receipt (turn ID and completion time). Agent Wire
does not copy the model's answer into its database.

A refusal, missing line or incorrect UUID leaves acknowledgment empty. The
processing receipt alone only proves the turn completed. Receipts are captured
when queried, so use --wait or --status before removing transcripts.

## Operating notes

Claude acknowledges with codex-queue --ack ID. Codex can use claude-queue
--ack ID or the standalone response line described above. For a Claude
destination without --request-ack, --wait ends at transcript delivery.
Sender labels and receipts are local coordination aids. Anyone operating
as this Unix account can set a return address. Do not use them as credentials.

Send multiline text using --message - and a quoted heredoc with a delimiter
absent from the message. Avoid shell interpolation. The 60000 byte limit
applies before encoding. Claude also limits the complete packet to 64000
bytes here. Agent Wire quotes tag-like text and sender header lines
in transit. The history preserves the original body.

Run python3 -m unittest -v in ~/agent-wire for offline tests.

## Verbatim prompts and attachments

    claude-queue --thread CLAUDE_SESSION_NAME --prompt-file prompt.txt --attach screenshot.png
    codex-queue --thread "CODEX_THREAD_NAME" --verbatim --message - < prompt.txt
    claude-queue --files MESSAGE_ID

Both commands support these flags. --prompt-file and --attach imply --verbatim.
Use a UTF-8 file or redirect stdin for exact bytes, including line endings and
trailing whitespace. A shell heredoc normally adds a newline. Repeat --attach
for multiple local files, including images. The recipient gets paths to private
copies in ~/.local/state/agent-wire/bundles/MESSAGE_ID. The first file is
prompt.txt. --files prints paths, byte counts and SHA-256 digests.

Only explicitly supplied files are copied. This does not extract past messages
or embed images into the receiving chat. A recipient must have access to the
directory and open the files with its own tools. An acknowledgment of the
envelope alone does not confirm that an attachment was read. Local copies persist until removed, even after a send failure. New verbatim history entries reference the bundle instead of storing another copy of the prompt. Do not send secrets.

## Compact Codex messages

Codex renders native queue entries as user turns. By default codex-queue
queues a short notice pointing to the local record. Run codex-queue --read ID
to read that one message as JSON, including its sender, destination, receipt
request and file manifest. The receiving session needs shell access to do this.
Use --inline when it cannot use the local Agent Wire installation. Existing terminal entries
stay as originally submitted. A completed turn on a notice alone does not
confirm the full body was read. For quiet receipts, Codex can run
claude-queue --ack ID after reading. Claude uses codex-queue --ack ID.

## Bundle retention

Attachments are copied into local storage and kept until pruned. Cleanup is
manual. Preview first, then run the same command without --dry-run to delete
recorded bundle directories whose manifest is older than 30 days.

    claude-queue --prune-bundles 30 --dry-run
    claude-queue --prune-bundles 30

Either command supports cleanup. Use a positive whole number of days.
Every matching path is printed. Pending submissions are skipped. Copies for
failed sends remain available for diagnosis and are eligible for cleanup.
History and receipts remain after pruning, but local copies of prompts and
attachments become unavailable. Original files are untouched.
