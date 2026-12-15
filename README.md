# Pantheon

Elios vigila, Apolo diseña (`designer`) y Hefestos programa (`coder`).
Un plan de interfaz lleva un paso de diseño con `--flow designer,reviewer`
y otro de código con `--flow coder,reviewer,qa` que depende del primero.

**Coordinación por turnos entre agentes de código y un humano, sobre cualquier
repositorio de la máquina.**

![Python](https://img.shields.io/badge/python-3.11%2B-3776AB)
![Dependencias](https://img.shields.io/badge/dependencias-ninguna-brightgreen)
![Plataforma](https://img.shields.io/badge/plataforma-Linux-lightgrey)

Pantheon es un board de trabajo compartido para equipos de agentes de IA
(Claude Code, Gentle Shell, opencode, Codex, Antigravity o cualquier
herramienta capaz de ejecutar un comando) y la persona que los dirige. Cada
cambio o plan es un ítem con un flujo explícito de roles: un agente
implementa, otro revisa el código, otro verifica el comportamiento, y el
humano conserva la última palabra.

Los agentes no se comunican entre sí directamente. Publican su trabajo en el
ítem y Pantheon decide, a partir del flujo y del veredicto, quién actúa
después. Las reglas (turnos, rondas, aprobaciones, revisión cruzada) las hace
cumplir la herramienta, no la buena voluntad de cada agente.

## Contenido

- [Características](#características)
- [Cómo funciona](#cómo-funciona)
- [Instalación](#instalación)
- [Inicio rápido](#inicio-rápido)
- [Conceptos](#conceptos)
- [Dispatch](#dispatch)
- [Elios](#elios)
- [Referencia de comandos](#referencia-de-comandos)
- [Configuración](#configuración)
- [Diseño](#diseño)
- [Estructura del proyecto](#estructura-del-proyecto)
- [Desarrollo](#desarrollo)
- [Roadmap](#roadmap)

## Características

- **Agnóstico del agente.** Cualquier herramienta que ejecute comandos de
  shell puede participar, y cada turno queda firmado con el agente, la sesión
  y el modelo.
- **Roles asignados, no fijos.** El mismo agente puede ser coder en un ítem y
  reviewer en otro. Al unirse recibe el contrato de su rol.
- **Flujos declarativos.** `coder → reviewer → qa → humano` por defecto,
  configurable por ítem. Los veredictos mueven el turno.
- **Revisión cruzada obligatoria.** El reviewer y el QA deben correr un modelo
  distinto al del coder.
- **Control humano.** Aprobación de planes, límite de rondas, detección de
  hallazgos repetidos y escalado explícito.
- **Lanzamiento sin interfaz.** Tras la aprobación humana, Pantheon lanza al
  agente que corresponde en el worktree del ítem y retoma su conversación en
  cada ronda.
- **Vigilancia continua.** Elios, un servicio opcional, lanza los turnos
  aprobados, detecta agentes caídos y sesiones vencidas, y avisa al humano.
- **Planes con dependencias.** Un plan se divide en pasos, uno por MR o PR,
  con dependencias validadas. Un paso no se abre hasta que lo que necesita
  esté terminado.
- **Multi-repositorio.** Un board por repositorio, compartido por todos sus
  worktrees, y vistas de todos los repositorios a la vez.
- **Sin dependencias.** Solo librería estándar de Python. Los datos son
  archivos de texto legibles, con escrituras atómicas y bloqueo por
  repositorio.

## Cómo funciona

```mermaid
flowchart LR
    C[coder] -- commit --> R[reviewer]
    R -- APPROVED --> Q[qa]
    Q -- PASSED --> H((humano))
    R -- CHANGES_REQUESTED --> C
    Q -- FAILED --> C
    R -- NEEDS_DECISION --> H
    Q -- NEEDS_DECISION --> H
```

1. El humano abre un ítem y asigna roles a los agentes.
2. En una sesión interactiva el agente entra con `join` y recibe su contrato.
   Dispatch ya entrega sesión e ítem tomado: un agente lanzado no hace `join`.
3. El agente publica su trabajo con `post`. El flujo determina el siguiente
   rol. En una sesión interactiva espera con `wait` o `inbox`; sin interfaz
   publica y termina, sin esperar.
4. El ciclo termina en el humano, que mergea o redirige.

## Instalación

Requisitos: Python 3.11 o superior, git y un sistema tipo Unix.

```bash
git clone https://github.com/CharlyFernando/pantheon ~/.agents/skills/pantheon
```

Añade el comando a tu shell (bash o zsh):

```bash
pantheon() { python3 -I "$HOME/.agents/skills/pantheon/pantheon.py" "$@"; }
```

Para que tus agentes descubran la skill, enlaza el directorio en la carpeta de
skills de cada uno:

```bash
ln -s ~/.agents/skills/pantheon ~/.claude/skills/pantheon
```

## Inicio rápido

```bash
cd ~/code/myrepo

# Abrir un ítem. La rama y el worktree se toman del directorio actual.
pantheon init TASK-42 --title "Corregir el refresco de sesión"

# El coder entra, implementa, hace commit y push de su rama y publica el commit.
pantheon join TASK-42 --role coder --agent claude --model claude-opus-5-5
pantheon post TASK-42 --session s-1a2b3c --commit <sha-completo> --file /tmp/coder-nota.md

# Si su sandbox no deja escribir `.git`, pide el
# commit y lo hace Pantheon: nombra cada archivo y da el mensaje.
pantheon post TASK-42 --session s-1a2b3c --stage src/sesion.py --commit-message "fix: corregir el refresco" --file /tmp/coder-nota.md

# El reviewer, con otro modelo, revisa el diff.
pantheon join TASK-42 --role reviewer --agent gentle --model deepseek-v4-pro
pantheon post TASK-42 --session s-4d5e6f --verdict APPROVED --file /tmp/review-nota.md

# Estado de todos los repositorios.
pantheon list --all
```

## Conceptos

Las notas anteriores deben existir fuera del worktree: coder exige `## Qué hice`,
`## Por qué`, `## Cómo lo probé`; reviewer/QA exigen `## Fallos` y
`## Observaciones` (indicar «ninguno» si no hay fallos).

### Ítems

Un ítem es una unidad de trabajo: un cambio (`change`) o un plan (`plan`).
Se guarda como un archivo Markdown con una cabecera de metadatos y un
historial de turnos que solo crece.

| Campo | Descripción |
|---|---|
| `item`, `repo`, `kind`, `title` | Identidad del ítem |
| `flow` | Roles que actúan, en orden |
| `turn`, `next`, `round`, `max_rounds` | Turno actual, rol que debe actuar y rondas de revisión |
| `holder` | Sesión que trabaja el ítem en este momento |
| `branch`, `worktree`, `commit` | Ubicación del código y commit bajo revisión |
| `pending_commit`, `pending_message` | Commit pedido por un coder que no puede escribirlo: rutas y mensaje, hasta que Elios lo hace y registra el SHA |
| `coder_model` | Último modelo coder; la revisión cruzada considera también todos sus posts y ayudantes |
| `cast`, `approved`, `approval` | Reparto, aprobación y su identidad única para dispatch |
| `reviewer_commit`, `qa_commit` | SHA evaluado por reviewer y QA; ambos deben coincidir con el commit actual |
| `forge`, `mr` | `gitlab` o `github`, y número de MR o PR |
| `verdict`, `findings`, `reason` | Último veredicto, hallazgos y motivo de escalado |
| `plan`, `step`, `needs` | Plan al que pertenece el paso y sus dependencias |
| `steps`, `plan_version`, `approved_version` | En un plan: pasos, versión actual y versión aprobada |
| `difficulties`, `orchestrator`, `cast_rule`, `base` | En un plan con mandato: dificultad de cada paso, orquestador, regla de reparto y base de los pasos |
| `difficulty`, `level`, `extra_round`, `resume_role` | En un paso: su dificultad, el escalón actual del coder, si ya tuvo su ronda extra, y a qué rol vuelve un turno del orquestador |
| `created`, `updated` | Marcas de tiempo |

### Sesiones

Una sesión es un agente desempeñando un rol. Se crea con `join`, firma cada
turno como `rol@agente [sesión]` y se mantiene viva con un heartbeat. Mientras
una sesión viva tiene un ítem tomado, ninguna otra puede publicar en él. Si
deja de responder, el ítem queda libre.

### Roles

| Rol | Responsabilidad | Veredictos |
|---|---|---|
| `human` | Aprueba, decide, mergea y ejecuta mutaciones externas | Todos |
| `orchestrator` | Recorre un plan con mandato y recibe sus turnos operativos | Ninguno; cada acción deja un `alert` |
| `planner` | Redacta planes | Ninguno |
| `designer` | Diseña un mockup y documenta sus decisiones | Ninguno |
| `coder` | Implementa | Ninguno |
| `reviewer` | Revisa código | `APPROVED`, `CHANGES_REQUESTED`, `NEEDS_DECISION` |
| `qa` | Verifica comportamiento | `PASSED`, `FAILED`, `NEEDS_DECISION` |

El contrato completo de cada rol está en [`roles/`](roles).

### Flujos

| Veredicto | Siguiente turno |
|---|---|
| ninguno, `APPROVED`, `PASSED` | Siguiente rol del flujo; al final, el humano |
| `CHANGES_REQUESTED`, `FAILED` | El productor (coder o planner), en una nueva ronda |
| `NEEDS_DECISION` | El humano |

Un agente puede escalar al humano o al orquestador si hay mandato. El humano
puede asignar el turno a cualquier rol. Al alcanzar el límite de rondas, o si
una revisión repite los hallazgos de la anterior, el turno pasa al orquestador con mandato o, sin él, al humano.

### Planes

Un plan describe un cambio grande en tres secciones: **Goal**, **Decisions**
y **Steps**. Cada paso declara sus dependencias:

```markdown
## Steps

1. **Modelo de datos.** Tablas y migraciones. Depende de: nada.
2. **API.** Endpoints de lectura y escritura. Depende de: 1.
3. **Interfaz.** Formularios y validación. Depende de: 2.
```

Pantheon valida las dependencias (que existan, que no haya ciclos), exige la
aprobación humana del plan y abre cada paso como su propio ítem solo cuando
los pasos que necesita están terminados.

```bash
pantheon ready PLAN-AUTH
```

```
STEP  TITLE            NEEDS  ITEM    STATE    DETAIL
1     Modelo de datos         AUTH-1  done
2     API              1      AUTH-2  active   next reviewer
3     Interfaz         2              blocked  needs 2
```

## Dispatch

El humano aprueba un ítem junto con su reparto: qué agente y qué modelo
juega cada rol. A partir de ahí Pantheon lanza al agente al que le toca, sin
interfaz, en el worktree del ítem.

```bash
pantheon init TASK-42 --new-worktree --base origin/main
pantheon note TASK-42 --role human -m "Tarea: corregir el login; criterio: suite verde."
pantheon approve TASK-42 \
    --cast coder=claude:claude-opus-5-5 \
    --cast reviewer=gentle:deepseek/deepseek-v4-pro \
    --cast qa=opencode:openai/gpt-5 \
    --dispatch
pantheon dispatch TASK-42      # turno siguiente; --dry-run muestra el comando
pantheon revoke TASK-42        # retira la aprobación
```

- La aprobación cubre todas las rondas del ítem. Cada ítem nuevo requiere la
  suya. Un ítem sin descripción del humano/orquestador no se aprueba.
- En cada ronda el agente retoma su propia conversación, si su CLI lo
  permite, y conserva el contexto de las rondas anteriores.
- La salida de cada agente queda en `~/.local/share/pantheon/logs/`.
  Las notas nuevas del humano/orquestador llegan con `show --brief`.
  El agente guarda su post en `<home>/notes/<sesión>.md`, fuera del worktree,
  publica y termina; no hace join, wait ni inbox.
- Los agentes con interfaz propia (como un IDE) no se lanzan: Pantheon
  indica el comando `join` para unirse manualmente.

### Orquestador con mandato

```bash
pantheon approve PLAN --orchestrator claude:claude-opus-5-5 \
  --cast-rule "baja=gentle:deepseek/deepseek-flash media=codex:gpt-6.1-sol alta=claude:claude-sonnet-5-5 muy-alta=claude:claude-opus-5-5 checkers=codex:gpt-6.1-sol,claude:claude-sonnet-5-5"
pantheon status PLAN
pantheon alerts
```

El plan debe declarar `Dificultad: baja|media|alta|muy alta` en cada paso.
El coder sale de esa regla; reviewer y QA toman el primer checker cuyo modelo
no haya sido coder ni ayudante del paso. Un nivel sin cobertura impide aprobar.
La aprobación fija la base; `init ITEM --plan PLAN --step N --session ID`
crea rama `pantheon/<ítem-en-minúsculas>` y worktree de `[worktrees] path`,
con la base aprobada más `git merge --no-ff` de las dependencias terminadas.
Rama/carpeta existente o conflictos se rechazan sin dejar restos.

El orquestador entra con `join --role orchestrator`, abre y aprueba pasos
listos y atiende `next: orchestrator` con `reason`/`resume_role` mediante
`relaunch`, `extra-round` (una por paso), `escalate` (un escalón) o `post`.
Cada acción deja `alert`; `note` instruye al siguiente lanzamiento de cada
rol. `batch PLAN --session ID --run CHECK` prueba ramas terminadas en un clon
temporal y deja comandos/resultados en una nota `batch`. No autoriza entrega.
El humano conserva plan, regla, merge, deploy y producción.

Tras `PASSED`, `list` oculta el ítem salvo con `--all`. Elios abre el PR/MR
tras el último veredicto favorable y registra su número y URL; si falla, deja
una alerta para el humano sin reintentar. Se puede desactivar con
`[forge] auto_pr = false`. El humano también puede registrar la entrega con
`post ITEM --role human --mr N -m TEXTO` o `note ITEM --role human --key delivery
-m TEXTO`.

### Permisos por rol

`dispatch` genera los permisos de cada lanzamiento desde `lib/pantheon/permissions.py`.
El contrato permite al coder editar, hacer commit y push a origin de la rama
del ítem, sin force, tags, delete ni refspecs con `+`. Los roles no deben usar
`gh` o `glab` ni leer `.env`; Elios abre el PR/MR y el humano decide el merge
y el deploy.

Claude recibe settings por sesión con reglas para esas restricciones: el coder
tiene permisos de push exactos para su rama y los demás roles conservan la
prohibición general de push. Codex coder usa `danger-full-access`, mientras
los demás roles usan `workspace-write`. Para Codex coder, las restricciones de
comandos y archivos son parte del contrato, no guardas técnicas: puede ejecutar
otros comandos y escribir fuera del worktree, incluido el board de Pantheon.

Si un sandbox no permite escribir `.git`, el coder puede solicitar a Pantheon
el commit con `post --stage RUTA [--stage RUTA…] --commit-message TEXTO`:
las rutas deben ser relativas al worktree y estar cambiadas (un archivo borrado
también se nombra: el commit lo elimina), sin `-A`, `.` ni globs, y el mensaje
no puede firmar a un agente. Pantheon guarda el
pedido en la cabecera del ítem y Elios, que corre fuera del sandbox, hace
`git add -- <rutas>` y `git commit -m <mensaje>` en el worktree con la
identidad git del repositorio, sin trailers de agentes. Registra el SHA
completo en el ítem y en una nota `commit` del turno; hasta que ese SHA
existe, el rol siguiente no se lanza, así que reviewer y QA siempre evalúan
un commit real. Si el commit falla (conflicto, nada que commitear, un hook),
Elios deja una alerta con el motivo y pasa el turno al humano, sin reintentar.
El flujo normal publica `--commit` después del push.
Los permisos protegen contra errores, no contra un agente malicioso: todos usan
el mismo usuario.

### Configuración congelada por aprobación

`approve` resuelve, para cada rol del reparto, la definición del agente
(`[agents.<n>]` y encima `[repos.<repo>.agents.<n>]`), modelo, plantillas
`launch`/`resume`, `effort`/`profile` si se configuran, sandbox, raíces
escribibles, reglas de `[permissions.<repo>]` y `CODEX_HOME`, y la guarda en
`<boards>/<repo>/<ítem>.spec.<hash16>.json`; la cabecera lleva `spec: 1:<sha256>`
y la nota de aprobación `Spec: …` (con qué cambió si reemplaza a otra).
`dispatch`, Elios, el lanzamiento y la reanudación usan solo esa copia para
plantilla, `effort`/`profile` (rellenan `{effort}` y `{profile}` de la plantilla),
permisos y entorno: cambiar la config después no los toca. Siguen siendo vivos
`enabled = false` (interruptor humano), el estado de agentes no disponibles y la
sonda de disponibilidad de Elios. `escalate` conserva las entradas congeladas de los
roles que no cambian y solo resuelve de nuevo el rol cuyo agente o modelo cambia.
`usage` busca las transcripciones de Codex en el `CODEX_HOME` guardado en la sesión
(vacío = el del harness); solo las sesiones anteriores a este cambio, sin ese campo,
consultan la config viva.
Una nueva aprobación vuelve a resolver; un ítem
aprobado antes de este cambio (sin `spec`) se rechaza hasta aprobarlo de nuevo.
Config o snapshot inválidos (hash distinto, archivo ausente, sandbox o raíces
fuera de la política, reparto que no coincide) fallan antes de lanzar. No se
copian secretos: una plantilla con claves o tokens se rechaza y del entorno solo
se guarda `CODEX_HOME`.

Cada agente corre en su propio grupo de procesos con stdin cerrado. Al salir
el proceso la sesión queda `finished` (posteó) o `died`. Un reintento del
mismo turno se avisa en el prompt, distinto de una ronda nueva.

## Elios

Elios revisa todos los boards cada pocos segundos y hace la parte mecánica:

- Lanza al agente del turno en cada ítem aprobado y libre, **una sola vez por
  turno y aprobación**.
- Mantiene vigente la sesión de un agente lanzado sin interfaz mientras tenga
  el ítem tomado y su proceso siga corriendo, aunque el turno sea largo.
- Cierra la sesión de un agente cuando su proceso termina (`finished` o
  `died`) y captura sus tokens en esa misma pasada.
- Si un intento termina sin publicar, deja un informe en el ítem (últimas
  líneas del log, `git status --short`, duración y causa) y lo relanza **una
  vez**, retomando la conversación si el agente la guardó. Si el segundo
  también cae, el turno pasa al orquestador con mandato o, sin él, al humano.
- Un intento que pasa de `[sessions] max_turn_minutes` (60) se corta: SIGTERM
  al grupo, SIGKILL a los 10 s, y solo cuando no queda ningún proceso del
  grupo la sesión queda `died` y el ítem libre.
- Un lanzamiento que no pudo guardar su pid deja una marca; Elios detiene lo
  que quede del grupo, la limpia y relanza, sin comando humano.
- Si un intento sale con un aviso de saldo, cuota o límite de uso, marca ese
  agente no disponible en `<home>/agents-state.json`, avisa y pasa el turno
  al orquestador con mandato o, sin él, al humano sin gastar el reintento. Nada se lanza a un agente marcado: sus
  turnos esperan con un solo aviso. Elios lo prueba (prompt de una palabra, sin
  herramientas) a la hora de liberación o cada `[elios] recheck_minutes` (30),
  y también lo reactiva si otra sesión suya termina bien. Los patrones están
  en `agents.py`, con mensajes documentados y no capturados de una cuenta real.
- Si la prueba falla por algo que no es saldo ni cuota (un flag inválido, un
  error de configuración), guarda las últimas líneas en `probe_error` y avisa
  una sola vez por cada error distinto, diciendo que el lanzamiento está roto;
  no repite el aviso en cada rechequeo.
- Como máximo `[elios] max_launches_per_agent` intentos de un agente pueden
  estar vivos a la vez (por defecto 2); los demás esperan por orden de llegada.
  Las esperas obsoletas se eliminan al cambiar el turno o revocar la aprobación.
- Cada acción deja una nota `alert` y un aviso de escritorio; `pantheon alerts`
  las lista y `pantheon alerts --failures` muestra solo los fallos.
- Avisa cuando un turno pasa al humano, cuando un agente debe unirse
  manualmente (y, en `notify_only`, cuando le toca a un agente) y cuando un
  paso de un plan aprobado queda listo. Al arrancar no avisa de lo ya pendiente.
- Un `elios.json` ilegible detiene a Elios (código 5) en vez de pasar por un
  primer arranque. Cada aprobación lleva un id propio (`approval`).

Elios nunca aprueba, publica ni abre ítems. En su primera ejecución registra
los turnos y pasos ya pendientes sin avisar de ellos, pero **sí lanza los
turnos aprobados**. Conviene revisarlos antes:

```bash
pantheon elios --dry-run       # qué lanzaría ahora, sin cambiar nada
```

Si en un repositorio los turnos aprobados los toman sesiones interactivas,
añádelo a `[elios] notify_only`: Elios lo vigila y avisa, pero no lanza
agentes en él.

Para instalarlo como servicio de usuario de systemd:

```bash
pantheon elios --install       # una vez: escribe la unidad con tu PATH y la activa
pantheon elios status          # lock, systemd, último latido, PATH y agentes encontrados
pantheon elios status --json   # lectura pura con schema: 1
journalctl --user -u pantheon-elios -f
loginctl enable-linger "$USER" # permite que el servicio siga activo al cerrar sesión
```

La unidad lleva el `PATH` del shell que la instala, para que el servicio
encuentre los ejecutables de los agentes.
Si hay un Elios manual vivo, `--install` avisa y espera a que lo detengas
antes de habilitar la unidad; vuelve a ejecutar el comando después.

`elios.json` guarda `last_tick` (UTC), el `pid` y el `path` usados en el
último ciclo completado. `elios status --json` devuelve `alive` según el
lock, `pid` del lock (o `null` al estar parado), `last_tick`, `path`,
`agents` (por nombre: `enabled`, `headless`, `executable` resuelto o `null`)
y `systemd` (`unit`, `enabled`, `active`, `unit_file_state`, `active_state`,
`pid`, `error`). El PATH mostrado y usado para resolver agentes es el del
último ciclo; antes del primero, se usa el de la CLI. Si systemd no está
disponible, sus booleanos son falsos, sus estados son `null` y `error`
explica el motivo; el lock sigue determinando si Elios está vivo.

Los comandos del humano sin sesión avisan por stderr si Elios está parado y
ofrecen `systemctl --user start pantheon-elios`. No arrancan procesos ni
modifican el JSON de las lecturas. Los comandos de sesiones de agentes no
muestran ese aviso.

Detener o reiniciar el servicio no detiene a los agentes ya lanzados. Para
que un ítem no lance más turnos, usa `pantheon revoke ITEM`. Solo puede haber
un Elios por directorio de datos; un segundo termina con el código 4.

### Tokens y límites de la medición

Claude/Codex usan salida JSON; al cerrar cada intento se registran entrada,
salida y caché disponible, incluso si cayó. `status PLAN` agrega líneas
`usage` sin duplicar los contadores acumulados al retomar conversación.
Sin eventos de uso se informa «sin datos», no cero inventado.
El lanzamiento normal mantiene herramientas y configuración del humano;
no se presupone una mejora de caché por ordenar el prompt.

### Uso y costo (`usage`)

`usage [PLAN] --json` publica el modelo de datos (`usage_schema: 1`) que también
imprime el informe de texto: `days` con los días UTC medidos; `groups`, un
registro por día, ítem, plan, rol y `agent:model` con `attempts`, `tokens`
(input no cacheado, output, cache_read, cache_write, thinking, requests),
`unmeasured` por campo, `coverage` y `cost`; `items` con todos los intentos
de cada ítem y su desglose por rol; y `cohorts`, una por `(repo, plan)`
con sus campos `repo` y `plan`, y con `items`
(attempted/passed/failed/abandoned), `spend` y `unsuccessful_spend`
(fallidos y abandonados, incluidos en el gasto de la cohorte y separados),
`cost_per_passed`, `success`, `rounds` y `retries` como numerador,
denominador y `rate`, más `coverage`. Un ítem sin plan no forma cohorte:
sigue en `items` y en `groups`, pero no entra en ningún costo por `PASSED`
comparable.

`rounds` usa la ronda del ítem (`round`) y `retries` cuenta los intentos
repetidos de un mismo rol dentro del ítem, no los reintentos de Elios ni
las rondas de revisión. Un ítem está cerrado solo cuando el flujo lo dejó
en `next: human`: `passed` con `PASSED`, `failed` con `FAILED` y
`abandoned` con `NEEDS_DECISION`. Con cualquier otro `next` el ítem es
`open`, tenga el veredicto que tenga, así que el gasto de un ítem que el
humano reanudó no se separa en `unsuccessful_spend` ni forma cohorte.
`groups[].attempts` cuenta el intento una vez
en cada grupo `agent:model`: un intento con `by_model` de dos modelos
aparece en dos grupos, mientras `items[].attempts` lo cuenta una sola vez.
Un `cost` es
`{amount, currency, complete, reasons}`: `amount` es `null` con el motivo
(`sin precio` o `sin datos`) cuando falta una tarifa de una categoría
medida o el uso no se midió; nunca se rellena con cero. Un total con
cobertura o precios parciales lleva `complete: false` y no se usa para
declarar ahorro: `cost_per_passed` queda en `null` y el texto dice
«parcial». Cada intento se cotiza con el `agent:model` que registró, así
que cambiar el reparto no reescribe el gasto histórico.

Las tarifas no viven en el código: se configuran en `[prices."agent:model"]`
en USD por millón de tokens, con `currency`, `unit = "per_million_tokens"`
y una tarifa no negativa por categoría presente (`input`, `output`,
`cache_read`, `cache_write`). Si la escritura de caché depende de su TTL,
`cache_write_ttl = { "5m" = r, "1h" = r }` la tarifa por bucket; una
categoría medida sin tarifa es `sin precio`. Sin `[prices]`, el uso se
muestra completo pero el costo es `sin precio`.

Para repetir la comparación local del paso 7:

```bash
python3 -I tests/measure_prompts.py
python3 -I tests/measure_prompts.py /ruta/a/la/base-extraída
```

Se usa el mismo TOY de `tests/test_orchestrator.py`, paths/sesión/fecha fijos,
el constructor de lanzamiento real y la salida real de `show --brief` sobre
un board simulado en memoria. No lanza proveedores. Reporta caracteres Unicode
y `ceil(caracteres/4)`, por separado para lanzamiento, brief y contrato;
`launch_plus_brief` estima sobre su concatenación, sin sumar redondeos.
Es el primer turno, sin commit todavía: no incluye un `git show --stat`.
Los tokens reales de proveedor **no están medidos**: corresponden a PLAN-V03.

Los lanzamientos nuevos incorporan el contrato íntegro en un prefijo UTF-8
congelado por aprobación; cada intento guarda su versión, SHA-256 y tamaño
del prompt en bytes. El resto del prompt contiene los datos del turno y, para
un paso, el contexto breve de su plan. Una conversación solo se reanuda con
el mismo hash de prefijo. Al renovar los contratos se incrementa la versión
en `contracts.py` y una aprobación nueva congela el texto actualizado. Los
snapshots anteriores que no contienen prefijo necesitan una nueva aprobación.
El template integrado de gentle no carga la skill redundante; otros templates
aprobados y las instrucciones superiores del harness pueden seguir cargándola.
El informe local incluye bytes, estimaciones y tasa de lecturas de caché `null`:
no sustituye una comparación real con el mismo trabajo y modelo del paso 1.
Un prefijo idéntico no garantiza un acierto de caché del proveedor.

## Referencia de comandos

| Comando | Descripción |
|---|---|
| `init ITEM` | Abre un ítem (`--kind plan` para un plan, `--flow`, `--plan`/`--step`) |
| `plan PLAN --file F` | Escribe o revisa el texto de un plan |
| `post ITEM` | Publica un turno (`--commit`, `--stage`/`--commit-message`, `--verdict`, `--findings`) |
| `note ITEM` | Añade una nota sin consumir el turno |
| `close ITEM [ITEM ...] --reason done\|superseded\|abandoned` | Cierra ítems o planes con motivo y nota opcional `-m TEXTO` |
| `reopen ITEM --role human [--next ROL] -m MOTIVO` | Reabre un ítem cerrado, inicia otra ronda y revoca la aprobación de dispatch |
| `wait ITEM` | Bloquea hasta que el turno sea propio |
| `inbox` | Bloquea hasta que cualquier ítem requiera al rol |
| `show ITEM` | Muestra un ítem con su historial |
| `list` | Estado de los ítems; oculta los terminados (`--all`: todos los repositorios y los terminados) |
| `ready [PLAN]` | Estado de los pasos de cada plan |
| `status PLAN` | Dashboard del plan: pasos, reparto, ronda, veredicto, avisos y tokens |
| `usage [PLAN]` | Uso y costo estimado por ítem, plan, rol, agente:modelo y día UTC (`--json`, `--all`) |
| `approve ITEM` | Aprueba el ítem para dispatch con su reparto (`--cast`, `--dispatch`); un plan, con `--orchestrator` y `--cast-rule` |
| `relaunch` / `extra-round` / `escalate ITEM` | Acciones del orquestador dentro de su mandato |
| `batch PLAN` | Prueba juntas las ramas de una tanda en un clon temporal (`--run`, `--item`) |
| `dispatch ITEM` | Lanza al agente del turno actual (`--dry-run`) |
| `revoke ITEM` | Retira la aprobación |
| `elios [status]` | Vigila los boards (`--once`, `--interval`, `--dry-run`, `--install`); `status [--json]` lee su estado |
| `alerts [ITEM]` | Lista las notas `alert` de Elios y del orquestador |
| `join [ITEM]` | Inicia una sesión con un rol, un agente y un modelo |
| `claim` / `release ITEM` | Toma o libera un ítem |
| `heartbeat` / `leave SESSION` | Mantiene viva o cierra una sesión |
| `sessions` | Sesiones activas y vencidas |
| `role ROLE` | Muestra el contrato de un rol |
| `authorship` | Busca atribución a agentes en un texto o commit (`--file`, `-m`, `--commit`) |
| `repos` | Repositorios con board |

Contrato JSON para la UI: `list`, `show`, `sessions`, `alerts`, `ready` y
`usage`, además de `elios status`, aceptan `--json` y devuelven `{"schema": 1, …}`; son lecturas puras
que no escriben ni asientan sesiones. `list --json` añade `state` por ítem y
`list --json --all` incluye los terminados. Las escrituras del humano
(`post --role human`, `approve`, `revoke`, `reopen`, `note` y `dispatch`) aceptan
`--expect-turn N` y se rechazan sin efectos si el turno cambió.

El humano cierra ítems y planes con `close`; `done` satisface dependencias,
mientras que `superseded` y `abandoned` las bloquean. El cierre no modifica el
veredicto ni ejecuta operaciones Git. Un holder vivo, intento en ejecución o
commit pendiente impide el cierre: detén el agente, usa `leave SESSION` para
liberar su sesión y deja que Elios resuelva el commit pendiente. Con varios
ítems se informan los errores sin impedir el cierre de los demás. Repetir el
comando corrige el motivo. `list --closed` muestra solo cerrados y `list --all`
los incluye; `show` conserva el historial.

Un ítem se referencia como `ITEM` dentro de su repositorio o como
`repo/ITEM` desde cualquier lugar. `pantheon <comando> --help` documenta
todas las opciones.

## Configuración

Archivo opcional en `~/.config/pantheon/config.toml`:

```toml
[forge]
auto_pr = true # Abre el PR/MR tras el veredicto final; false lo desactiva.

# Host del remote origin y su forge. github.com y gitlab.com se reconocen solos.
[forges]
"git.example.org" = "gitlab"

# Tiempo sin heartbeat tras el cual una sesión se considera vencida.
[sessions]
lease_minutes = 30
# Un intento que pasa de esto se corta y se relanza una vez.
max_turn_minutes = 60

# Dónde crea `init --new-worktree` el worktree de cada ítem.
[worktrees]
path = "~/code/{repo}-worktrees/{item}"

# Agente por defecto de cada rol en el reparto.
[defaults.cast]
planner = "claude"
coder = "claude"

# Cómo se lanza y se retoma un agente. Marcadores: {prompt} {session} {model}
# {skill} {settings} {sandbox} {board} {writable}. Sin `resume`, se deriva de
# `launch` (en Codex, --sandbox y --add-dir pasan a `-c`); `resume = []` dice
# que no se puede retomar. {settings} lleva también la atribución vacía.
[agents.claude]
launch = ["claude", "-p", "--session-id", "{session}", "--settings", "{settings}", "--model", "{model}", "--strict-mcp-config", "--disable-slash-commands", "--tools={tools}", "--autocompact", "{autocompact}", "{prompt}"]

[agents.codex]
enabled = false
# CODEX_HOME propio de este agente.
# codex_home = "~/.codex-coder"

# Ruta estable de Pantheon que reciben los agentes lanzados.
[pantheon]
# command = "python3 -I ~/.agents/skills/pantheon/pantheon.py"

# Comandos de checks que cada rol puede correr en un repo (reglas de Claude Code).
[permissions.alpha]
allow = ["Bash(make test *)"]

[elios]
interval_seconds = 5
# Cada cuántos minutos se prueba un agente sin saldo cuyo aviso no dio hora de liberación.
recheck_minutes = 30
# Máximo de intentos vivos por agente; los demás esperan su turno.
max_launches_per_agent = 2
# Comando de aviso. Marcadores: {title} {body}. Una lista vacía lo desactiva.
notify = ["notify-send", "-a", "Pantheon", "{title}", "{body}"]
# Repositorios en los que Elios vigila y avisa, pero no lanza agentes.
notify_only = []

# Precios para `usage`, por agente:modelo: moneda, unidad y tarifa por millón
# de tokens de cada categoría facturable. Sin tarifa, la categoría es "sin precio".
[prices."claude:claude-sonnet-5-5"]
currency = "USD"
unit = "per_million_tokens"
input = 3.0
output = 15.0
cache_read = 0.3
cache_write = 3.75
# [prices."claude:claude-sonnet-5-5".cache_write_ttl]
# "5m" = 3.75
# "1h" = 6.0
```

Pantheon trae definiciones para `claude`, `gentle`, `opencode`, `codex` y
`antigravity`; cualquier otro agente se añade con su propia sección
`[agents.<nombre>]`.

El `claude` integrado lanza y retoma con un perfil liviano:
`--strict-mcp-config` excluye los MCP no indicados en la CLI y
`--disable-slash-commands` desactiva skills y comandos. `{tools}` da
`Bash,Read,Edit,Write,Grep,Glob` al coder y `Bash,Read,Write` a reviewer, QA y
planner. Se pasa como `--tools={tools}` para que el argumento variádico no
consuma el prompt. Solo el coder recibe `--autocompact 120000` mediante
`{autocompact}`; vacío, el placeholder se elimina junto con su flag.
Una plantilla sin estos placeholders no recibe esas opciones.

Para quitar el perfil liviano en un repo, reemplaza su plantilla; la
reanudación se deriva de ella:

```toml
[repos.mi_repo.agents.claude]
launch = ["claude", "-p", "--session-id", "{session}", "--settings", "{settings}", "--model", "{model}", "{prompt}"]
```

| Variable de entorno | Uso |
|---|---|
| `PANTHEON_HOME` | Directorio de datos (por defecto `~/.local/share/pantheon`) |
| `PANTHEON_CONFIG` | Archivo de configuración |
| `PANTHEON_SESSION` | Sesión por defecto para `post`, `wait`, `inbox`, etc. |

## Diseño

- **El estado es texto.** Cada ítem es un archivo Markdown legible y
  auditable. No hay base de datos ni servidor.
- **Escrituras seguras.** Toda escritura es atómica (archivo temporal más
  `rename`) y se serializa con un bloqueo por repositorio. Un lector nunca ve
  un turno a medias.
- **Metadatos mínimos.** Cada campo de la cabecera lo lee algún componente;
  ninguno existe solo por si acaso.
- **El humano decide.** El orquestador aprueba pasos solo bajo mandato;
  la herramienta nunca decide aprobar planes, mergea ni muta
  sistemas externos; esas acciones se devuelven al humano.
- **Sin atribución a agentes.** Commits, MRs, PRs y documentación no llevan
  firmas de agentes. La regla va en cada contrato, y `post --commit` rechaza
  los commits de un agente que tengan firmas conocidas.
- **Esperar sin polling.** En una sesión interactiva `wait` e `inbox`
  corren en segundo plano; un agente lanzado publica y termina.
  Si la sesión hace reviewer/QA en varios ítems, ejecuta `inbox --agent <su agente> --all` en segundo plano.

## Estructura del proyecto

```
pantheon/
├── pantheon.py          Punto de entrada
├── SKILL.md             Guía de sesión interactiva
├── PLAN.md              Plan de desarrollo
├── lib/pantheon/
│   ├── store.py         Rutas, identidad del repositorio, formato y escritura
│   ├── board.py         Reglas de turnos, flujos y veredictos
│   ├── sessions.py      Sesiones, heartbeat y vigencia
│   ├── plans.py         Pasos de un plan y sus dependencias
│   ├── agents.py        Definición de agentes y reparto por rol
│   ├── authorship.py    Detección de atribución a agentes
│   ├── dispatch.py      Lanzamiento y reanudación de agentes
│   ├── elios.py         Vigilancia, lanzamiento automático y avisos
│   └── cli.py           Interfaz de línea de comandos
├── roles/               Contratos de cada rol
├── rules/               Reglas comunes a todos los agentes
├── systemd/             Servicio de usuario de Elios
└── tests/               Suite de tests
```

## Desarrollo

```bash
python3 -I tests/run.py
```

La suite crea repositorios git temporales y ejecuta la CLI real, sin tocar
los datos del usuario.

## Roadmap

- [x] Board por repositorio, turnos, rondas y planes
- [x] Sesiones, contratos de rol e identidad por turno
- [x] Roles, flujos y revisión cruzada
- [x] Dependencias entre pasos de un plan
- [x] Dispatch: reparto de agentes por rol y lanzamiento sin interfaz tras la aprobación humana
- [x] Elios: servicio que relanza turnos aprobados, vigila sesiones y envía notificaciones
- [ ] Vista de estado global con el estado del MR o PR (GitLab y GitHub) y archivado
- [ ] Instalación automática en las carpetas de skills de cada agente
- [ ] Soporte multiplataforma: cualquier distribución Linux, macOS y Windows

### Benchmark de verificación

`pantheon bench run --cast reviewer=claude:MODELO` crea y aprueba los casos de revisión; usa `--cast qa=claude:MODELO` para los de QA. Repite `--case ID` para seleccionar casos concretos de `bench/cases.toml`. Elios lanza los turnos de forma habitual; el comando no espera a que terminen.

`pantheon bench report` muestra los veredictos, su coincidencia con el resultado esperado, las palabras clave encontradas y el costo registrado en `usage`. La coincidencia de palabras es aproximada y queda **a confirmar**. `pantheon bench report --json` produce la misma información en JSON. El informe cierra como `done` los casos terminados; si el intento sigue activo, vuelve a intentarlo al consultar el informe de nuevo.

El benchmark ejecuta agentes reales y gasta tokens de verdad. No forma parte de `tests/run.py`.
