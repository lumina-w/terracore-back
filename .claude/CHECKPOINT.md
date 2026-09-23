Estado al 2026-09-23 12:40 UTC. El checkpoint anterior (rama fix/align-django-version, Django 6.0.8) quedó cerrado con el PR #100, mergeado el 2026-09-17.

Flujo Claude y CI de ramas, alineado con terracore-front: PRs #162, #164 y #165, mergeados a dev por auto-merge. Claude commitea, pushea y abre el PR contra dev sin pedir permiso. automerge-dev.yml arma squash auto-merge en todo PR no-draft a dev que venga de una rama del repo, salvo forks y Dependabot (filtra por github.event.pull_request.user.login, no por github.actor). stg y main los mergea la usuaria a mano siempre. delete-merged-branches.yml barre cada 12 h (04:30 y 16:30 UTC). Los dos workflows son byte-idénticos en back y front y se cambian juntos. La regla completa está en CLAUDE.md § Claude workflow.

Causa encontrada: automerge-dev.yml armaba el auto-merge con GITHUB_TOKEN, así que el merge lo hacía github-actions[bot], y GitHub no dispara workflows por lo que hace ese token. Desde #162 ningún merge a dev corrió codeql, security ni commit-lint en push, y las ramas no se borraban al mergear (el #161, mergeado a mano, sí hizo las dos cosas). Cambio aplicado: automerge-dev.yml usa PROMOTE_TOKEN en back y front. Se verifica con el merge del PR que trae este checkpoint: su rama debe borrarse al mergear y commit-lint debe correr en dev.

Pendiente en back: nada de esta tarea.
