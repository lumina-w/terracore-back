Estado al 2026-09-23 12:17 UTC. El checkpoint anterior (rama fix/align-django-version, Django 6.0.8) quedó cerrado con el PR #100, mergeado el 2026-09-17.

Flujo Claude y CI de ramas, alineado con terracore-front: PRs #162 y #164, ambos mergeados a dev por auto-merge. Claude commitea, pushea y abre el PR contra dev sin pedir permiso. automerge-dev.yml arma squash auto-merge en todo PR no-draft a dev que venga de una rama del repo, salvo forks y Dependabot (filtra por github.event.pull_request.user.login, no por github.actor). stg y main los mergea la usuaria a mano siempre. delete-merged-branches.yml barre cada 12 h (04:30 y 16:30 UTC). Los dos workflows son byte-idénticos en back y front y se cambian juntos. La regla completa está en CLAUDE.md § Claude workflow.

Hallazgo sin resolver: "Automatically delete head branches" está activo, pero no borró la rama del PR #164 (mergeado por auto-merge a las 11:57 UTC; la rama seguía viva a las 12:16). Sí borró la del #162. Mientras no se aclare, el barrido cada 12 h es la limpieza que sí funciona.

Pendiente en back: nada de esta tarea.
