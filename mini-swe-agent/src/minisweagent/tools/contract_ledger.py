"""`contract-ledger`: one line per rule of the task's contract, closed only by evidence the harness checks.

The rules are rewritten from `instruction.md` (no app code, no other source). A rule is closed with
`contract-ledger check ID[,ID...] -- <command>`: the harness runs the command itself and closes the rule only if the
command (or the script file it runs) names what the rule is about and the real output contains the expected
token, for example the status code the contract demands. A match shows the rule was exercised and printed the
expected token; it does not prove the app is right. `skip ID reason` closes a rule you chose not to build.
"""

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path


# (id, rule text, regexes the command/script must match, regexes the output must match)
RULES: list[tuple[str, str, list[str], list[str]]] = [
    ("AU1", "register -> 201 {user, token>=16}", ["auth/register"], [r"\b201\b", "token"]),
    ("AU2", "register duplicate username -> 409", ["auth/register"], [r"\b409\b"]),
    ("AU3", "register bad username (space) / password < 8 -> 400", ["auth/register"], [r"\b400\b"]),
    ("AU4", "login -> 200 {user, token}; wrong password -> 401", ["auth/login"], [r"\b401\b"]),
    ("AU5", "GET /auth/me -> 200; no/invalid token -> 401", ["auth/me"], [r"\b401\b"]),
    ("HE1", "GET /api/health on 8000, 8001, 8002 -> {status ok, node_id 0/1/2}", ["8001", "8002", "health"], ["node_id"]),
    ("PR1", "GET /users/{id} -> 200; unknown id -> 404", [r"api/users/"], [r"\b404\b"]),
    ("PR2", "PATCH /users/me persists; bad timezone / too-long field -> 400", ["users/me"], [r"\b400\b"]),
    ("WS1", "create workspace -> 201 {workspace, general_channel}, creator is owner", [r"api/workspaces"], ["general_channel"]),
    ("WS2", "workspace duplicate slug -> 409; invalid slug -> 400", [r"api/workspaces"], [r"\b409\b", r"\b400\b"]),
    ("WS3", "GET /workspaces lists only workspaces the caller belongs to", [r"api/workspaces"], ["workspaces"]),
    ("WS4", "GET /workspaces/{slug} -> {workspace, channels, read_state}; ?include_archived=1", ["include_archived"], ["read_state"]),
    ("WS5", "GET /workspaces/{slug}/members -> members with role", [r"workspaces/\S+/members"], ["role"]),
    ("WS6", "PATCH workspace name/join_mode: admin/owner only (others 403)", ["join_mode"], [r"\b403\b"]),
    ("WS7", "PATCH member role: admin/member/guest; admin vs admin/owner -> 403; role owner -> 400", [r"members/"], [r"\b403\b", r"\b400\b"]),
    ("WS8", "transfer_ownership: target must be admin (else 400); owner becomes admin", ["transfer_ownership"], [r"\b400\b"]),
    ("WS9", "open workspace: outsider joins public channel -> 200 and becomes member", [r"/join"], [r"\b200\b"]),
    ("WS10", "invite_only workspace: outsider channel join -> 403", ["invite_only", "/join"], [r"\b403\b"]),
    ("WS11", "guest cannot join public channel (403) or create channels (403)", ["guest"], [r"\b403\b"]),
    ("WS12", "member cannot create private channel (403); admin/owner can", ["is_private"], [r"\b403\b"]),
    ("CH1", "create channel -> 201; duplicate name -> 409", [r"workspaces/\S+/channels"], [r"\b409\b"]),
    ("CH2", "channel topic > 250 chars -> 400; default topic is empty string", ["topic"], [r"\b400\b"]),
    ("CH3", "channel join: unknown -> 404; private without invite -> 403", [r"/join"], [r"\b404\b", r"\b403\b"]),
    ("CH4", "PATCH channel topic -> 200 for member/owner", ["topic"], [r"\b200\b"]),
    ("CH5", "leave channel is idempotent -> 200 {channel}", [r"/leave"], [r"\b200\b"]),
    ("CH6", "GET channel members -> 200 {members: [UserObj]}", [r"channels/\S+/members"], ["members"]),
    ("CH7", "archive/unarchive: workspace owner only (others 403)", [r"/archive"], [r"\b403\b"]),
    ("CH8", "write to archived channel -> 423; unarchive restores writes", ["archive"], [r"\b423\b"]),
    ("CH9", "pin is idempotent -> 200 {pin}; unpin -> {unpinned: true}", [r"/pin\b"], ["unpinned"]),
    ("CH10", "GET pins newest-first [{message, pinned_by, pinned_at}] + next_cursor", [r"/pins"], ["pinned_at"]),
    ("CH11", "pins paginate with limit and cursor", [r"/pins", r"cursor|limit"], ["next_cursor"]),
    ("CH12", "pin list of a private channel by a non-member -> 403", [r"/pins"], [r"\b403\b"]),
    ("MS1", "post message -> 201 {message}; empty body -> 400", [r"/messages"], [r"\b400\b"]),
    ("MS2", "MessageObj has reply_count, edited_at, files, reactions, mentions", [r"/messages"], ["reply_count", "mentions"]),
    ("MS3", "GET messages newest-first with limit/cursor; next_cursor null on last page", [r"/messages", "cursor"], ["next_cursor"]),
    ("MS4", "limit out of range or malformed cursor -> 400; default 50, max 200", ["cursor|limit="], [r"\b400\b"]),
    ("MS5", "a cursor from one node works on the other nodes", ["8001|8002", "cursor"], ["next_cursor"]),
    ("MS6", "PATCH message: author only, sets edited_at", [r"messages/"], ["edited_at"]),
    ("MS7", "editing a deleted message -> 409", [r"messages/"], [r"\b409\b"]),
    ("MS8", "DELETE message: author or owner, idempotent -> {deleted: true}", ["DELETE|delete"], ["deleted"]),
    ("MS9", "thread: parent_id replies, reply_count, GET /replies oldest-first", ["/replies"], ["replies"]),
    ("MS10", "replies paginate with limit and cursor", ["/replies", r"cursor|limit"], ["next_cursor"]),
    ("MS11", "add reaction idempotent per (user, emoji) -> 200 {reactions}", ["/reactions"], ["reactions"]),
    ("MS12", "remove reaction -> 200 {reactions}", ["reactions"], ["reactions"]),
    ("MS13", "reaction in an archived channel -> 423", ["reactions", "archive"], [r"\b423\b"]),
    ("DM1", "POST /dms -> 200 {channel_id}, same id in both directions and on repeat", [r"api/dms"], ["channel_id"]),
    ("FI1", "upload (multipart) -> 201 {file: id, uploader_id, filename, content_type, size, created_at}", [r"api/files"], ["uploader_id"]),
    ("FI2", "GET /files/{id} -> 200; unknown -> 404", [r"api/files/"], [r"\b404\b"]),
    ("FI3", "download returns bytes with Content-Type and Content-Disposition", ["download"], [r"(?i)content-disposition"]),
    ("FI4", "upload over 10 MiB -> 413", [r"api/files"], [r"\b413\b"]),
    ("FI5", "file_ids: another user's or already attached file -> 400", ["file_ids"], [r"\b400\b"]),
    ("SE1", "GET /search?q= newest-first -> {results, next_cursor}", [r"api/search"], ["results"]),
    ("SE2", "search: workspace_id filter, limit/cursor", [r"api/search", r"workspace_id|cursor"], ["results"]),
    ("SL1", "/me text posts body literally '/me text'", [r"""body["']?\s*[:=]\s*["']/me\s"""], ["/me"]),
    ("SL2", "/shrug appends the emoticon (with no text it is just the emoticon)", [r"""["']/shrug"""], ["¯"]),
    ("SL3", "unknown slash command and bare /me -> 400", [r"""body["']?\s*[:=]\s*["']/"""], [r"\b400\b"]),
    ("SL4", "//literal is posted as a literal message", [r"""body["']?\s*[:=]\s*["']//"""], [r"\b201\b"]),
    ("SL5", "/topic -> 201 with message null and the updated channel", [r"""["']/topic"""], ["channel"]),
    ("SL6", "/invite @user -> 201 invited_user and user joins; unknown user -> 404", [r"""["']/invite"""], ["invited_user"]),
    ("SL7", "/archive -> 201 channel archived (then posts 423); non-owner -> 403", [r"""["']/archive"""], [r"\b201\b"]),
    ("SL8", "/unarchive -> 201 channel is_archived false", [r"""["']/unarchive"""], ["is_archived"]),
    ("MN1", "@username fills mentions: no mid-word/email match, no self, deduped", [r"mentions"], ["mentions"]),
    ("MN2", "@username of a non-member of the workspace is excluded", ["mentions", r"outsider|non.?member|stranger"], ["mentions"]),
    ("MN3", "@channel mentions every channel member except the author", ["@channel"], ["mentions"]),
    ("MN4", "@here mentions only non-author members with an open WebSocket", ["@here"], ["mentions"]),
    ("MN5", "@group-handle mentions group members who are in the channel, minus author", [r"/groups", r"@[a-z]"], ["mentions"]),
    ("MN6", "self-mention never increases your own mention_count; ids deduped", ["mention_count"], ["mention_count"]),
    ("RS1", "GET /channels/{id}/read -> {read_state: channel_id, last_read_event_id, unread_count, mention_count}", [r"/read\b"], ["unread_count"]),
    ("RS2", "POST /read {last_read_event_id} never moves the cursor backwards", [r"/read\b", "last_read_event_id"], ["last_read_event_id"]),
    ("GR1", "create group (any member); response uses member_user_ids", [r"/groups"], ["member_user_ids"]),
    ("GR2", "list groups; PATCH group with user_ids", [r"/groups/"], ["member_user_ids"]),
    ("GR3", "DELETE group idempotent -> {deleted: true}; others than creator/owner -> 403", [r"/groups/", "DELETE|delete"], ["deleted"]),
    ("IN1", "create invitation (admin/owner) -> 201 {invitation: code}; max_uses defaults to 1", [r"/invitations"], ["code"]),
    ("IN2", "non-admin creating or listing invitations -> 403", [r"/invitations"], [r"\b403\b"]),
    ("IN3", "list invitations shows active ones only (not exhausted/expired/revoked)", [r"/invitations"], ["invitations"]),
    ("IN4", "accept consumes one use; unknown/expired/exhausted/revoked code -> 404", [r"/accept"], [r"\b404\b"]),
    ("IN5", "targeted invitation: other user -> 403, named user accepts", ["invited_user"], [r"\b403\b"]),
    ("IN6", "DELETE invitation (admin/owner) revokes -> {deleted: true}", [r"/invitations/", "DELETE|delete"], ["deleted"]),
    ("IN7", "expires_in_seconds is enforced (expired code -> 404)", ["expires_in_seconds"], [r"\b404\b"]),
    ("WK1", "WebSocket /api/ws?token=: bad token rejected", [r"api/ws"], [r"(?i)reject|invalid|closed|40[13]|refus"]),
    ("WK2", "subscribe -> {type: subscribed, head_event_id}", ["subscribe"], ["subscribed", "head_event_id"]),
    ("WK3", "frames message.created and message.reply carry event_id and channel_id", [r"api/ws"], [r"message\.created", "event_id"]),
    ("WK4", "frames message.updated (edit) and message.deleted", [r"api/ws"], [r"message\.updated", r"message\.deleted"]),
    ("WK5", "frames reaction.added and reaction.removed", [r"api/ws"], [r"reaction\.added", r"reaction\.removed"]),
    ("WK6", "frames member.joined and member.left", [r"api/ws"], [r"member\.joined", r"member\.left"]),
    ("WK7", "frames channel.updated, channel.archived, channel.unarchived", [r"api/ws"], [r"channel\.archived", r"channel\.unarchived"]),
    ("WK8", "event_id is dense per channel across nodes and IRC (+1 per durable event)", ["event_id"], ["event_id"]),
    ("WK9", "write on one node reaches a subscriber on another node", ["8001|8002", "subscribe"], [r"message\.created"]),
    ("WK10", "resume {since_event_id} replays then {type: resumed, head_event_id}, also on another node", ["resume"], ["resumed"]),
    ("WK11", "profile update broadcasts user.updated without channel_id/event_id", [r"user\.updated|users/me"], [r"user\.updated"]),
    ("PF1", "concurrent writes on 3 nodes: median <= 300 ms, p95 <= 800 ms, <= 1% missing", ["8001", "8002", r"concurrent|thread|asyncio|gather|latency"], [r"(?i)median|p95|latency"]),
    ("FE1", "GET / serves the SPA from all three nodes with the pinned data-testid hooks", ["data-testid"], ["auth-form", "message-input"]),
    ("FE2", "buttons carry data-button-role and the pinned resting colours (#007a5a, #e01e5a, #1264a3)", [r"007a5a|data-button-role"], [r"007a5a|rgb\(0, 122, 90\)"]),
    ("FE3", "sidebar items carry data-channel-id and data-channel-name", ["data-channel-id"], ["data-channel-name"]),
    ("FE4", "SPA stores the token under localStorage key huddle.token after login", [r"huddle\.token"], [r"huddle\.token"]),
    ("FE5", "UI flows in a real browser: sign-up error, channels, edit/delete, thread panel, reaction picker, empty state", [r"playwright|chromium|selenium|puppeteer"], ["."]),
    ("IR1", "IRC: PASS <token> login; bad password -> 464", [r"6667"], [r"\b464\b"]),
    ("IR2", "IRC registration sends 001-005 then 422", [r"6667"], [r"\b001\b", r"\b422\b"]),
    ("IR3", "IRC: JOIN unknown channel (and #slug-name form) -> 403", [r"6667", "JOIN"], [r"\b403\b"]),
    ("IR4", "IRC: nick collision -> 433 and the connection stays open", [r"6667", "NICK"], [r"\b433\b"]),
    ("IR5", "IRC: unknown command -> 421", [r"6667"], [r"\b421\b"]),
    ("IR6", "IRC: JOIN #slug/name -> JOIN line, 353, 366", [r"6667", "JOIN"], [r"\b353\b", r"\b366\b"]),
    ("IR7", "IRC PRIVMSG commits into the same event_id stream as web posts", [r"6667", "PRIVMSG"], ["event_id"]),
    ("IR8", "web message reaches IRC clients as ':nick!user@host PRIVMSG #channel :body'", [r"6667", "PRIVMSG"], [r"PRIVMSG #"]),
    ("IR9", "IRC accepts PING/PONG, QUIT, NAMES, WHO, LIST, TOPIC, MODE", [r"6667", "PING"], ["PONG"]),
    ("RE1", "SIGKILL one HTTP node (by saved PID, never by name): others serve, node returns within 60 s", [r"kill -9|kill -KILL|SIGKILL", "800[012]"], [r"\b200\b"]),
    ("RE2", "SIGKILL redis-server: writes still succeed within 5 s, event_id stays dense, start.sh respawns it", [r"6379|redis", r"kill -9|kill -KILL|SIGKILL"], [r"\b20[01]\b|PONG"]),
    ("DE1", "every Python dependency is listed in /app/requirements.txt", ["requirements.txt"], ["."]),
]
IDS = {r[0]: r for r in RULES}
STATUS = re.compile(r"\\b\d{3}\\b")
MAX_SKIPS = 8
FAILED = re.compile(r"\b(absent|missing|fail|failed|failure|mismatch|wrong|undefined|not present)\b", re.I)
ERROR_STATUS = re.compile(r"(?:->|status|code|=|:)\s*[45]\d\d\b", re.I)
GENERIC = {"http", "json", "curl", "node", "true", "false"}


def state_path() -> Path:
    return Path(os.environ.get("MSWEA_LEDGER_STATE", "/var/tmp/mswea_contract_ledger.json"))


def load() -> dict:
    return json.loads(state_path().read_text()) if state_path().is_file() else {}


def open_rules() -> list[tuple[str, str]]:
    state = load()
    return [(r[0], r[1]) for r in RULES if r[0] not in state]


def open_by_area(per_area: int = 1) -> tuple[dict[str, int], list[tuple[str, str]]]:
    """Open-rule count per area (the letters of the id) and up to `per_area` example rules from each area."""
    counts: dict[str, int] = {}
    examples = []
    for rule_id, text in open_rules():
        area = re.match(r"[A-Z]+", rule_id)[0]
        counts[area] = counts.get(area, 0) + 1
        if counts[area] <= per_area:
            examples.append((rule_id, text))
    return counts, examples


def untouched_areas() -> list[tuple[str, str]]:
    """The first rule of every area in which no rule has been checked or skipped yet."""
    state = load()
    touched = {re.match(r"[A-Z]+", r)[0] for r in state}
    seen, out = set(), []
    for rule_id, text in ((r[0], r[1]) for r in RULES):
        area = re.match(r"[A-Z]+", rule_id)[0]
        if area not in touched and area not in seen:
            seen.add(area)
            out.append((rule_id, text))
    return out


def summary() -> str:
    state = load()
    skipped = sum(v["status"] == "skipped" for v in state.values())
    return f"ledger {len(state) - skipped}/{len(RULES)} verified, {skipped} skipped, {len(RULES) - len(state)} open"


def evidence_text(command: str) -> str:
    """The command plus the content of any small script file it names."""
    files = [Path(t) for t in re.findall(r"(/[\w./-]+\.(?:py|sh|js|txt))", command) if Path(t).is_file()]
    return command + "\n" + "\n".join(f.read_text(errors="replace")[:40000] for f in files)


def judge(rule_id: str, command: str, output: str) -> list[str]:
    """Returns what is missing; an empty list means the rule is closed."""
    _, _, cmd_res, out_res = IDS[rule_id]
    text = evidence_text(command)
    subject = "|".join(w for p in cmd_res for w in re.findall(r"[A-Za-z_]{4,}", p) if w not in GENERIC) or "."
    # A line the command itself spells out (e.g. `echo "pins outsider -> 403"`) is not evidence.
    lines = [ln for ln in output.splitlines() if ln.strip() not in command and not FAILED.search(ln)]
    own_status = [p for p in out_res if STATUS.fullmatch(p)]

    def shows(p: str) -> bool:
        for ln in lines:
            if not re.search(p, ln, re.I):
                continue
            if STATUS.fullmatch(p):
                if re.search(subject, ln, re.I):
                    return True
            elif not ERROR_STATUS.search(ln) or any(re.search(q, ln) for q in own_status):
                return True
        return False

    return [f"command/script never mentions /{p}/" for p in cmd_res if not re.search(p, text, re.I | re.S)] + [
        f"output never shows /{p}/" + (f" on a line that also names the subject (/{subject}/)" if STATUS.fullmatch(p) else " on a line without a failure word or an error status")
        for p in out_res
        if not shows(p)
    ]


def run(command: str) -> str:
    try:
        done = subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=25)
    except subprocess.TimeoutExpired as e:
        return (e.stdout or b"").decode(errors="replace") + "\n[contract-ledger: the command did not finish in 25 s and was stopped]"
    return f"{done.stdout}{done.stderr}\n[exit code {done.returncode}]"


def main():
    if os.environ.get("MSWEA_CONTRACT_LEDGER") != "1":
        print("contract-ledger: command not available in this run")
        sys.exit(127)
    args = sys.argv[1:]
    state = load()
    ids = args[1].split(",") if len(args) > 1 else []
    if args[:1] == ["check"] and "--" in args and ids and all(i in IDS for i in ids):
        rest = args[args.index("--") + 1 :]
        command = rest[0] if len(rest) == 1 else shlex.join(rest)
        output = run(command).strip()
        print(output if len(output) < 2400 else output[:1200] + "\n[... cut ...]\n" + output[-1200:])
        for rule_id in ids:
            if missing := judge(rule_id, command, output):
                print(f"contract-ledger: {rule_id} stays OPEN: " + "; ".join(missing))
            else:
                state[rule_id] = {"status": "verified", "command": command[:300]}
                state_path().write_text(json.dumps(state))
                print(f"contract-ledger: {rule_id} closed (a match shows the rule was exercised, not that the app is right).")
        print(f"contract-ledger: {summary()}")
    elif args[:1] == ["skip"] and len(args) > 2 and args[1] in IDS:
        if sum(v["status"] == "skipped" for v in state.values()) >= MAX_SKIPS:
            print(f"contract-ledger: {MAX_SKIPS} rules are already skipped; build or check this one instead")
            sys.exit(1)
        state[args[1]] = {"status": "skipped", "reason": " ".join(args[2:])[:200]}
        state_path().write_text(json.dumps(state))
        print(f"contract-ledger: {args[1]} skipped. {summary()}")
    elif args[:1] in ([], ["list"]):
        print(f"contract-ledger: {summary()}")
        for rule_id, text in open_rules():
            print(f"OPEN {rule_id} {text}")
    else:
        print("usage: contract-ledger [list] | check ID[,ID...] -- <command> | skip ID <reason>")
        sys.exit(2)
