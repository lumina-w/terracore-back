# Roadmap (terracore-back)

Pending items for this repo, from the product owner's decisions of 2026-10-03.
The product-wide roadmap, with the full description of each item, lives in
`terracore-docs` (`docs/roadmap-*.md`). This file only lists what changes here.

## Next

- **An admin must not be able to modify another admin.** The server has to refuse changing the role
  or state of, or deleting, another admin (today only the UI hides those actions).
- **A facility is mandatory.** Creating records, `/sync/` pushes and CSV imports must be refused
  without a facility (Semilla has exactly one). Matching onboarding flow in `terracore-front`.
- **Import from Excel besides CSV**, with the matching change in `terracore-front`.
- **Add the Hortalizas crop type** (also in `terracore-front`).
- **WhatsApp notifications.** Sending is built (Cloud API, opt-in preferences); pending: owner setup in Meta (see DEPLOYMENT.md). Was: in-app only. Planned: a WhatsApp
  integration that sends them (preferences live in `terracore-front`).
