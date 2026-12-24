# Security status and responsible demo use

## Current prototype limitations

Stage 2 enforces server-side role-based access control, guest read-only isolation (`is_demo = 1` sample data only), unique `WRK-`/`EMP-` identity codes, connection request/approval/disconnection workflows, and append-only `audit_logs` on work-entry and connection actions.

Remaining prototype limitations before production use on real worker records:
- **Verification status**: Registered accounts start with `verification_status = 'registered'`. Phone OTP, government ID, and legal identity verification are not yet implemented.
- **Account self-service export/deletion**: Individual account-scoped export and deletion are not yet exposed.
- **Voice UI integration**: Frontend voice-first auth, guest `DEMO MODE` UI restrictions, and voice employer disambiguation are scheduled in Stages 3–5.

## Destructive reset protection

`DELETE /api/data` deletes every work entry in the configured database. It is an operator-only demo reset, not a worker self-service deletion feature.

- The endpoint is disabled when `ADMIN_DELETE_TOKEN` is unset.
- When enabled, requests must include `Authorization: Bearer <ADMIN_DELETE_TOKEN>`.
- Keep the token in the hosting provider's secret environment settings. Never commit it to Git or expose it in frontend JavaScript.
- Do not enable this endpoint on a public service unless an operator specifically needs it and understands that it deletes all records.

Individual worker data export, deletion, and consent withdrawal require authenticated worker identities and scoped storage. Those capabilities are not implemented yet.

## Next security milestones

1. Add worker and employer authentication.
2. Associate every work entry and consent record with an authenticated worker identity.
3. Enforce authorization on reads, writes, employer confirmation, and payment updates.
4. Add an append-only audit trail for status changes and consent events.
5. Implement account-scoped export and deletion, then test isolation between users.
