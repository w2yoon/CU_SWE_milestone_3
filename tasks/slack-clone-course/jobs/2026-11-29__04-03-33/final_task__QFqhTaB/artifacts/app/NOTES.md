Plan:
- Build a self-contained Python HTTP/API service with shared durable JSON state.
- Implement auth, workspaces, channels, messages, threads, reactions, pins, files, search, roles/invitations/groups/read state.
- Add WebSocket and IRC gateways plus three-node start script.
- Add SPA with pinned selectors and basic end-to-end flows.
- Verify files, startup, health, and representative API/UI behavior.
Verified:
- Three HTTP health endpoints and SPA serving.
- Registration, workspace/general channel creation, message creation/retrieval across nodes.
- Topic update, message edit/thread reply, reactions, pins.
- Added pin listing/unpin, reaction removal, read-state retrieval.
- Verified search, slash commands, WebSocket subscribe and message.created delivery, IRC registration/PING.
- Verified workspace PATCH, POST archive/unarchive, channel leave idempotency, and archived write handling.
Final smoke verification:
- py_compile, executable start script, requirements file, all three health endpoints, and SPA served successfully.
- Auth duplicate registration, wrong login, bearer /me, workspace detail, files/DMs, search, groups, invitations, archived writes, WebSocket subscribe/delivery, and IRC registration/PING exercised.
- Verified malformed limit/cursor return 400, IRC bad channel returns 403 and valid JOIN numerics.
- Fixed and verified SPA thread reply selector; tested replies across nodes and WebSocket resume frame.
- Resilience verified with the active supervisor: killed saved node-1 PID recovered within 3 seconds; killed Redis port owner recovered within 3 seconds; surviving nodes stayed healthy.
- Cross-node WebSocket polling fan-out verified: subscribe on 8002 received message.created from a write on 8000.
- Mention resolution verified with second user (@bob -> user id 2), profile validation and workspace per-channel read_state verified.
- Chromium headless verified initial SPA hooks; served UI includes edit/delete/edited hooks, thread/reaction controls.
Known limitations to prioritize if time permits:
- Contract ledger remains unclosed; advanced permissions, complete pagination cursors, full IRC bridge, and some UI settings flows may be incomplete.
- IRC bridge fully verified: token PASS registration, valid/invalid JOIN, IRC PRIVMSG persisted to web, and web message delivered to IRC as PRIVMSG.
- Guest public/private channel creation both verified as 403; member listing responses include user fields and roles.
- Verified workspace member role demotion and owner-only transfer_ownership to an existing admin.
- Verified authenticated WebSocket rejects invalid token (401) and accepts valid token (101).
- Verified full durable event sequence: message.created, message.updated, reaction.added, reaction.removed, message.deleted.
- Verified durable WebSocket resume across nodes replays message.created and message.updated before resumed.
- Verified served SPA on all nodes contains the core pinned auth/channel/message/thread/reaction/edit/delete/forms hooks.
- Final live smoke after latest changes: login, workspace/channel creation, messages, edit, reaction, pin, thread, search, read state, invalid WebSocket authentication, IRC registration/PING, and all three health endpoints passed.
- Final corrected smoke: register/login/workspace/channel/message/edit/reaction/pin/thread/search/read, WebSocket 401, IRC registration/PING, and health 8000-8002 all passed.
