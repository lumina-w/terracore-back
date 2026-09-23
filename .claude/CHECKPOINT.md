Estado al 2026-09-23 13:30 UTC. Cambio en curso: PR #167.

Flujo git y CI unificado en los seis repos de producto (terracore-back, terracore-front, terracore-page, okroot-back, okroot-front, okroot-page). Regla completa en CLAUDE.md § Shared git flow, bloque idéntico en los seis entre los marcadores shared-git-flow:start/end. Archivos byte-idénticos en los seis: automerge-dev.yml, commit-lint.yml, pr-title.yml, validate-pr-base.yml, delete-merged-branches.yml, promote-dev-to-stg.yml y .commitlintrc.json (tipos y scopes cerrados, scope obligatorio, 72 caracteres; seo y a11y incluidos como scopes). Sin hooks locales: lefthook y commitlint.config.js salieron de terracore-page. Dependabot excluido del auto-merge y con prefijos chore(deps)/chore(ci).

Bloqueo: el secret PROMOTE_TOKEN no existe en ningún repo. automerge-dev.yml y promote-dev-to-stg.yml lo necesitan: hasta que exista, el job enable falla con error explícito y los PR de esta unificación quedan abiertos sin auto-merge. Cuando exista, re-correr el job enable de cada PR.

Pendiente de la usuaria en Settings de cada repo (Claude no tiene permiso de admin): agregar como checks requeridos en dev "PR base must follow dev -> stg -> main" (solo terracore-back y terracore-front lo tienen hoy) y "PR title (Conventional Commits)" (ninguno lo tiene).
