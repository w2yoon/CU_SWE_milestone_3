Final sampler: api-coverage --resilience passed 120/120, 0 DOWN/ERROR/MISSING/WRONG.
Verified: cluster/node IDs, Redis and HTTP respawn, auth, profiles, workspaces/channels, roles/invitations/groups, messages/threads, reactions/pins, files, search, slash/read state, WebSocket, IRC registration/bridge, UI hooks.
Directly tested: cross-node core CRUD, validation, pagination response, message lifecycle, thread, edit/reload/delete, reactions, pins, read state, SPA hooks, IRC numerics.
Remaining direct checks: permission matrix, malformed cursors, websocket resume frames, full browser interaction.
Files: /app/app.py, /app/irc.py, /app/start.sh, /app/requirements.txt.
Additional direct verification: Chromium login, token hydration, workspace/channel selection, visible message input, send button, and rendered message. WebSocket raw handshake, subscribe, and dynamic resume all return required frames. Permission script verified 401/400/409/423/200 statuses. Final known state remains 120/120 coverage and resilience green.
Final Chromium verification: authenticated fresh workspace, channel selection, message row, thread panel opening, thread input/send controls, and three emoji options all rendered successfully.
