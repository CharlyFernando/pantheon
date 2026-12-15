---
name: pantheon
description: >
  Úsala cuando varios agentes y el humano se coordinan por turnos sobre un
  cambio o un plan: pasar un commit a revisión, responder una review,
  esperar al otro rol, escribir o aprobar un plan, o cuando el usuario dice
  "pantheon", "pásalo al reviewer" o nombra un ítem del board.
---

Elios vigila, Apolo diseña (`designer`) y Hefestos programa (`coder`).
Un plan de interfaz lleva un paso de diseño con `--flow designer,reviewer`
y otro de código con `--flow coder,reviewer,qa` que depende del primero.

# Pantheon: sesión interactiva

Coordina cambios y planes por repositorio. Los worktrees comparten board;
solo la CLI edita sus ítems, nunca los archivos del board a mano.
[README.md](README.md) documenta dispatch, Elios, permisos, configuración y metadata.

## Comandos y sesiones

```bash
pantheon() { python3 -I "$HOME/.agents/skills/pantheon/pantheon.py" "$@"; }
pantheon init TASK-42 --title "Corregir el login"
pantheon join TASK-42 --role coder --agent claude --model claude-opus-5-5
pantheon show TASK-42 --brief
pantheon post TASK-42 --session s-1a2b3c --commit <sha-completo> --file /ruta/fuera-del-worktree/nota.md
# un coder que no puede escribir `.git`: Pantheon hace el commit
pantheon post TASK-42 --session s-1a2b3c --stage src/login.py --commit-message "fix: corregir el login" --file /ruta/fuera-del-worktree/nota.md
pantheon list --all
```

Con `--stage` (una vez por archivo, relativo al worktree y cambiado) y
`--commit-message` (una línea, sin firmas de agentes), el coder pide el commit
en vez de hacerlo cuando su sandbox no permite escribir `.git`. Pantheon hace
el commit fuera del sandbox y registra el SHA antes de lanzar al reviewer; si
falla, el turno pasa al humano con una alerta. Normalmente el coder hace commit
y push de la rama del ítem; PR, merge y deploy son del humano.

`join` devuelve la sesión y su contrato; `role ROL` lo vuelve a mostrar.
Usa el modelo exacto que ejecutas. Todo agente publica con `--session` o
`PANTHEON_SESSION`; el humano usa `--role human` sin heredar esa variable.
`repo/ITEM` funciona desde cualquier directorio.

`join ITEM` toma el ítem si toca tu rol; `claim ITEM --session ID` lo toma
más tarde. Un post lo libera. Mientras otra sesión viva lo tiene, no puedes
publicar. Los comandos con sesión renuevan su heartbeat; en un trabajo largo
usa `heartbeat ID`. `sessions` muestra las sesiones y `leave ID` cierra una.
El lease es de 30 minutos por defecto; un PID registrado también debe vivir.
Antes de trabajar toma el ítem: Elios puede lanzar un turno aprobado libre.

## Contratos y flujo

Lee `role ROL` antes de actuar y `show ITEM --brief` para la tarea, las
últimas descripciones y el plan. No excedas el paso autorizado.

| Rol | Resultado |
|---|---|
| planner | Plan, sin implementación |
| designer | Mockup y decisiones en un commit; `Qué hice`, `Por qué`, `Cómo lo probé` |
| coder | Commit en la punta de su rama; `Qué hice`, `Por qué`, `Cómo lo probé` |
| reviewer | Diff y contexto, sin ejecutar; `Fallos` y `Observaciones` |
| qa | Comportamiento ejecutado, comandos y resultados; `Fallos` y `Observaciones` |
| orchestrator | Acciones dentro del mandato aprobado |

Los flujos por defecto son `coder,reviewer,qa` y, para planes,
`planner,reviewer`; `init --flow` fija otro. El post sin veredicto o con
`APPROVED`/`PASSED` avanza; `CHANGES_REQUESTED`/`FAILED` vuelve al productor;
`NEEDS_DECISION` va al humano. Reviewer y QA publican veredicto salvo al
escalar, usan un modelo distinto de todos los coders y ayudantes declarados,
y evalúan el mismo SHA para completar el flujo. Una revisión con hallazgos
repetidos o sin rondas pasa al orquestador con mandato, o al humano.

No agregues comentarios inline salvo directivas necesarias. No atribuyas
commits ni textos públicos a agentes: [regla común](rules/autoria.md).
Escala con `--next human` si cambia el diseño aprobado, hay desacuerdo tras
un intercambio o se necesita una mutación externa; entrega el comando como
`! <comando>`. El flujo, no el agente, elige el siguiente rol normal.

## Planes y orquestador

```bash
pantheon init PLAN-X --kind plan --title "…"
pantheon plan PLAN-X --session ID --file plan.md
pantheon ready PLAN-X
pantheon init X-1 --plan PLAN-X --step 1
```

El plan lleva `Goal`, `Decisions` y `## Steps`: pasos numerados, uno por
propósito, con `Dificultad: baja|media|alta|muy alta` para un mandato y
`Depende de: 1, 2` o `Depende de: nada`. Se validan dependencias y ciclos.
Solo el humano aprueba el plan; revisar su texto sube la versión y exige
reaprobación. Los pasos se abren cuando la versión está aprobada y sus
dependencias terminadas (`--ignore-needs` permite omitir esta última guarda).
Sin `--new-worktree`, un paso sin mandato ni ubicación explícita usa el checkout
actual; si se lanza desde el principal, trabaja allí.

El humano puede aprobar con `approve PLAN --orchestrator agente:modelo
--cast-rule REGLA`. La regla asigna coder por dificultad y checkers con otro
modelo. El orquestador entra con `join --role orchestrator`, abre y aprueba
pasos listos, instruye con `note`, prueba tandas con `batch --run` y atiende
turnos operativos con `relaunch`, `extra-round`, `escalate` o `post`.
`status PLAN` muestra progreso y tokens; `alerts` muestra sus decisiones.
Plan, regla y entrega externa siguen siendo del humano. La referencia y el
formato completo de la regla están en el README.

En review: un hallazgo de otro paso es `deferred:<paso>`, no bloquea;
trabajo fuera del paso es `scope`; contradecir una decisión exige al humano.

## Cómo publica el humano

```bash
pantheon post PLAN-X --role human --verdict APPROVED -m "Plan aprobado"
pantheon post TASK-42 --role human --next coder -m "Continuar con esta corrección"
pantheon post TASK-42 --role human --mr 128 -m "Entrega registrada"
pantheon note TASK-42 --role human --key delivery -m "Entrega realizada"
```

Sin `--next` ni veredicto, el humano responde sin mover el turno. `note`
añade información sin consumirlo. `approve ITEM --cast …` autoriza dispatch;
no equivale a PR, merge ni deploy.

## Esperar y cerrar el turno

En una sesión interactiva, ejecuta `wait ITEM --session ID --after-turn N`
o `inbox --session ID` en segundo plano y para. `inbox --role human --all`
es el inbox humano; `--handed-to human` despierta al recibir una entrega.
Un timeout de inbox sale con 2. No hagas polling manual.
Una sesión interactiva que hace reviewer/QA en varios ítems ejecuta `inbox --agent <su agente> --all` en segundo plano.
Con interfaz, usa un ítem por sesión o `/clear` entre ítems. Si el turno no necesita conversación, conviene usar `dispatch`.

Si te lanzaron sin interfaz, no hagas join ni esperes: publica y termina;
Pantheon te relanza. Los contratos contienen ese cierre único.

Checks: `python3 -I ~/.agents/skills/pantheon/tests/run.py`.

El humano cierra ítems o planes con `close ITEM [ITEM ...] --reason done|superseded|abandoned [-m TEXTO]`; `done` satisface dependencias.
`list --closed` muestra los cerrados; detener sesiones activas y resolver commits pendientes antes de cerrar.
