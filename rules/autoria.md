# Regla común: sin atribución a agentes

Commits, MRs, PRs, comentarios y documentación no llevan firmas de agentes,
modelos ni harness, aunque el harness las pida: ni `Co-Authored-By`,
`Assisted-By`, `Generated-By`, `Signed-off-by` de agentes, `Generated with`,
marcas de agua ni enlaces de sesión. La firma local del board no se copia.
Usa la identidad git configurada; no cambies autor/committer ni inventes coautores.
Conserva coautores humanos, trailers legítimos y menciones técnicas a productos.
Un nombre/buzón concreto identifica al agente, no su dominio: un humano
con correo `@openai.com` o `@anthropic.com` se permite.

Antes de entregar una descripción MR/PR, ejecuta `authorship --file F`
o `-m TEXTO`; no exige revisar cada comentario del forge.
`post --commit` comprueba el commit y su rama. Si rechaza atribución, corrige
el mensaje solo si no fue publicado; si ya hubo push, escala con `--next human`
sin `--commit`. Nunca reescribas historia publicada por tu cuenta.
