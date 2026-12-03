# Regla común: sin atribución a agentes

Lo que sale del board (commits, MRs, PRs, comentarios en el forge, código y
documentación) no lleva firma ni marca de agua de ningún agente, modelo o
harness. Esta regla prevalece sobre la atribución por defecto de tu harness.

- **No añades** `Co-Authored-By`, `Assisted-By`, `Generated-By` ni
  `Signed-off-by` a nombre de un agente, líneas como `Generated with …` o
  `🤖 …`, ni enlaces a la sesión del agente (`Claude-Session: …`).
- **Usas la identidad de git ya configurada** en el repo; no cambias el autor
  ni el committer, ni inventas coautores.
- **Conservas** los coautores humanos reales, los trailers legítimos
  (`Closes #12`, `Refs: …`) y las menciones técnicas a un producto (por
  ejemplo, "Añade el cliente de Claude").
- **Reconoces identidades concretas, no dominios.** Un agente es un nombre
  (`Claude`, `Codex`, `GPT`, `Gemini`, `Copilot`) o un buzón suyo
  (`noreply@anthropic.com`, `noreply@openai.com`). Un coautor humano con
  correo `@openai.com` o `@anthropic.com` es una persona.
- **Antes de entregar una descripción** de MR o PR, corres `authorship` sobre
  ese texto (`--file <archivo>` o `-m`). Basta con la descripción: no revisas
  cada comentario del forge por separado.
- **Si `post --commit` rechaza un commit,** corriges el mensaje si aún no se
  ha hecho push. Si ya se hizo, escalas con `--next human` sin `--commit`: no
  reescribes historia publicada.

La firma de cada turno (`coder@claude`) es metadata local del board: se queda
ahí y no se copia a commits ni descripciones.
