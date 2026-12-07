# Estado del plan de Pantheon

La versión de fiabilidad PLAN-V02 se gestiona en el board. Este archivo
resume lo implementado y lo que sigue fuera; no sustituye su aprobación.

## Steps

Pasos originales, con su estado actual. Los pasos 7–9 siguen fuera de PLAN-V02.

1. **Núcleo — hecho.** Board compartido por repositorio, turnos, rondas,
   metadata y escrituras protegidas. Depende de: nada.
2. **Sesiones y roles — hecho.** Identidad, contratos, heartbeat y claim.
   Depende de: 1.
3. **Flujos — hecho.** Roles y modelos distintos frente a coders y ayudantes;
   commits y veredictos sobre el mismo SHA. Depende de: 2.
4. **Dependencias del plan — hecho.** Plan versionado, aprobación humana,
   dependencias y ready. Depende de: 1.
5. **Dispatch — hecho.** Reparto aprobado, permisos por rol, grupo de procesos,
   stdin cerrado, conversación retomada y sin superposición. Depende de: 2, 3, 4.
6. **Elios — hecho.** Un reintento por caída, timeout del grupo, informes,
   alertas, saldo/cuota y servicio con PATH de instalación. Depende de: 5.
7. **Status, forge y archive — fuera.** Falta estado global del forge y
   archivado; `status PLAN` local ya existe. Depende de: 1.
8. **Bootstrap y escritorio — fuera.** Enlaces automáticos y atajo de estado.
   Depende de: 6, 7.
9. **Portabilidad — fuera.** macOS y Windows sin dependencias POSIX y suite
   verificada en esas plataformas. Depende de: 5.

PLAN-V02 incorpora además descripciones por rol y `show --brief`, uso de tokens
por intento sin inventar datos ausentes, autoría sin firmas de agentes,
orquestador con mandato/reparto por dificultad, base y merges de dependencias,
escalado/ronda extra y prueba de tandas. La entrega se registra con `--mr`
o nota `delivery`, sin publicación automática.

## Paso actual: PLAN-V02, 7

Simplificar SKILL, README y contratos; quitar código y tests muertos;
comparar el tamaño del lanzamiento y `show --brief` del mismo plan de juguete.
Los tokens estimados no son consumo real de proveedor: esa medición queda
para PLAN-V03. Este paso no se declara revisado ni pasado hasta sus veredictos.

## Fuera de esta versión

- Estado global del forge, consulta GitLab/GitHub y archivado de ítems/worktrees.
- Bootstrap automático de skills, comando global y atajo de escritorio.
- Portabilidad verificada en macOS y Windows (se usan fcntl y señales POSIX).
- Etapa `verify`, checkout limpio, campo `author_models`, exigir otro proveedor,
  ID de conversación declarado por el agente, `log ITEM` y `wait --handed-to`.
- README en inglés, demo pública y caso real.

El humano conserva aprobación/cambio del plan y regla, push, PR, merge,
deploy y toda mutación externa. Los permisos previenen errores, no agentes
maliciosos que comparten el usuario del sistema.
