Plan:
- Build self-contained Python HTTP service with shared SQLite persistence.
- Serve ports 8000/8001/8002 and supervise Redis-compatible process if available.
- Implement auth, workspaces/channels/messages, reactions/pins, DMs/files/search, roles/invites/groups/read state.
- Add WebSocket and IRC gateways where feasible.
- Add SPA with all pinned test IDs and exact button colors.
- Verify files, startup, health, core API, UI, and gateways before submit.
Verified:
- Shared SQLite REST persistence across nodes.
- HTTP health on 8000/8001/8002.
- Redis supervised on 6379.
- IRC listener and PASS registration/PING.
- WebSocket handshake, subscribe, and cross-node message.created delivery with dense event IDs.
Remaining risks:
- Audit restart/resilience and key API/UI behavior.
- Improve missing contract routes and pagination if time permits.
Latest verified:
- Targeted invitation mismatch returns 403; revoked invitation acceptance returns 404.
- Reaction responses include emoji/count/user_ids.
- Invalid file attachment ownership returns 400.
- Search, pagination validation, role promotion/transfer, workspace updates, groups, DMs, files, IRC bridge, and WebSocket fan-out tested.
- Browser verified sign-up auto-login, workspace/channel rendering, message posting, edit toolbar with edited indicator, deletion, thread panel, and emoji picker/reaction flow.
