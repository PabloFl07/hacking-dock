# TUI — Diseño A, «Paneles»

> Spec de desarrollo. Corresponde a «Después de la fase 1 — TUI» de `diseno.md` §19.
> Fecha: 2026-12-24. La interfaz va en inglés; este documento, en español.

## 1. Qué hay que hacer

Una interfaz con Textual sobre el `core` que ya existe: ver las auditorías y las imágenes, crear, arrancar, abrir la shell, parar, archivar, borrar y construir imágenes viendo el progreso.

**Material**, en `docs/features/tui/`:

| Qué | Para qué |
|---|---|
| `reference/app.py`, `hdock.tcss`, `fake.py` | Aplicación que funciona, con datos inventados. Se prueba con `uv run --with textual python app.py` desde su carpeta |
| `screens/*.png` | Capturas de esa aplicación. Son el resultado esperado |

**Qué manda si algo no coincide:** este documento para el comportamiento; `hdock.tcss` y las capturas para el aspecto. La letra de las capturas no cuenta: la pone la terminal.

**Cómo usar la referencia:** el tema, `hdock.tcss` y los widgets se pueden copiar casi tal cual. `fake.py` y todo lo que lo usa se sustituye por `core`. No es la TUI terminada: sus acciones no hacen nada real, y no incluye las pantallas de §6.

### No entra

- Lo de la fase 2 (grabaciones, `scope`, `install`, `close`).
- `setup` y `prune`: siguen solo en el CLI.
- Lógica nueva en `core`. Si parece necesaria, hay que parar y preguntar.

## 2. Estructura

```
src/hdock/
├── text.py            # _ago, _bytes, _size y _DATE_FORMAT, movidos desde cli/main.py
├── cli/main.py        # gana el comando `tui`
└── tui/
    ├── __init__.py
    ├── app.py         # HdockApp y el tema
    ├── main_screen.py # pantalla principal
    ├── dialogs.py     # diálogos
    ├── widgets.py     # tablas, detalle, KeyHint
    ├── build.py       # estado de una build y su hilo
    └── hdock.tcss     # tiene que incluirse en el paquete instalado
```

- `tui/` solo llama a funciones públicas de `core`. Nunca a `podman` ni a `subprocess`.
- El CLI y la TUI muestran igual las fechas y los tamaños: por eso se mueven a `text.py`. La salida del CLI no cambia.
- `hdock tui` abre la interfaz. `hdock` a secas sigue mostrando la ayuda. Sin terminal interactiva: `UsageError`, como en `shell`.
- Importar Textual **dentro** del comando, para que el resto del CLI no arranque más lento.
- Dependencia nueva: `textual>=8.2,<9`. La referencia está probada con la 8.2.8.

## 3. Pantalla principal

Medidas en celdas de terminal.

| Zona | Tamaño |
|---|---|
| Engagements | El resto del alto y del ancho |
| Images | 11 filas |
| Detalle | 44 columnas |
| Build, plegada | 3 filas; oculta si no ha habido ninguna build en esta ejecución |
| Build, desplegada | 15 filas; oculta el panel de imágenes |
| Barra de teclas | 1 fila |

### Según el tamaño de la terminal

| Clase | Cuándo | Qué cambia |
|---|---|---|
| `-narrow` | Menos de 110 columnas | El detalle pasa debajo, en dos columnas. Images se oculta y `i` lo intercambia con Engagements. La build plegada ocupa una fila sin borde; desplegada, solo muestra la salida |
| `-short` | Menos de 30 filas | Images se oculta. La build desplegada ocupa 12 filas |

El mínimo es 80×24.

### Datos

| Dónde | Origen |
|---|---|
| Engagements | `engagements.list_all()`. Sin fecha: `unknown`. Sin modos: `-` |
| Images | `images.list_all()`. Built: `today HH:MM` si es de hoy; si no, `_ago`. En `$warning` si `images.is_outdated()` |
| Detalle, casi todo | El `EngagementStatus` de la fila |
| Detalle, Changed y Files | `workspaces.describe()`: recorre todos los archivos, así que va en un hilo y mientras tanto se muestra `…` |
| Aviso del detalle | `status.warning`, con el texto de `core`. Si es `no container` y no hay aviso, el texto de la referencia |

- Refrescar al arrancar, tras cada acción, al volver de la shell y cada 5 segundos. No refrescar con un diálogo abierto.
- El refresco conserva la fila seleccionada **por ID**, no por posición. Si los datos no han cambiado, no se toca la tabla: parpadearía y volvería a medir los archivos.
- Las carpetas ajenas (`engagements.foreign_dirs()`) se avisan una vez al arrancar, con una notificación.

### Colores

Están en `THEME`, en `reference/app.py`. En el TCSS solo se usan variables, nunca valores. El estado se escribe siempre con palabras: el color no es la única pista.

## 4. Acciones

Las teclas y los textos de cada estado están en `ACTIONS`, en la referencia. Una tecla que no corresponde al estado no hace nada.

| Tecla | Estados | Qué hace |
|---|---|---|
| `Enter` | running, stopped | Abre la shell (§5) |
| `s` | stopped | `engagements.start` |
| `x` | running | `engagements.stop`. Sin confirmar, como en el CLI |
| `a` | stopped, no container | `workspaces.archive` y diálogo de resultado (§6) |
| `d` | todos | Depende del caso: ver abajo |
| `n` | siempre | Diálogo de creación: `images.list_all`, `engagements.create` |
| `b` | siempre | Diálogo de build (§6). Si ya hay una en marcha, despliega su salida |
| `l` | si hay build | Despliega o pliega la salida |
| `/` | siempre | Filtro (§6) |
| `i` | `-narrow` | Cambia entre Engagements e Images |
| `Tab` | siempre | Siguiente panel |
| `j`, `k`, flechas | tablas | Mover la selección |
| `^p` | siempre | Paleta: solo las acciones de hdock que se pueden usar en ese momento, más `Delete only the container` |
| `q`, `^q` | siempre | Salir. Con una build en marcha, pregunta (§6) |

### Borrar

| Caso | Qué hace `d` |
|---|---|
| Normal | `workspaces.check_deletable`, diálogo que exige escribir el nombre y `workspaces.delete` |
| `no workspace`, `foreign` o `mismatched` | Confirmar y `engagements.remove_container`. Los datos no se tocan. El texto de la acción es `Delete the container` |

- El botón `Delete` solo se activa con el nombre exacto. `Enter` con cualquier otra cosa lo cancela.
- `Created` y `Last change` salen de `Workspace.age` e `idle`, con `_ago`, como en el CLI.
- Si tiene contenedor, añadir el aviso del CLI: se pierde también lo que haya fuera de `/workspace`.
- `Archive first` no aparece si está en marcha. Tras archivar bien, vuelve al diálogo de borrado; el nombre hay que escribirlo igualmente.
- `Delete only the container` de la paleta: `[y/N]` en un diálogo y `engagements.remove_container`.

### Crear

- Validar con `paths.is_valid_engagement_id` mientras se escribe.
- Imagen marcada por defecto: la más reciente. Si no hay ninguna, el diálogo lo dice y ofrece construir una.
- Si `create` falla (por ejemplo, el ID ya existe), el error sale **dentro del diálogo** y no se pierde lo escrito.
- Al terminar, la nueva auditoría queda seleccionada.

### Mientras algo está en marcha

Parar un contenedor puede tardar 10 segundos. Durante la acción, su estado se muestra como `stopping…`, `starting…`, `archiving…` o `deleting…`, y no admite otra acción. Las demás auditorías, sí.

## 5. Lo que no se ve en las capturas

Son los puntos donde es fácil equivocarse. Los cuatro primeros ya están resueltos en la referencia.

1. **`core` bloquea.** Todas sus llamadas van en un hilo (`@work(thread=True)`), menos la shell. Los widgets solo se tocan desde el hilo principal.
2. **La build no puede esperar a la pantalla.** Con `call_from_thread` en `on_line`, la build se quedaría parada mientras hay una shell abierta, porque Textual está suspendido. El hilo solo añade líneas a una cola, y la pantalla la vacía con un temporizador.
3. **Cancelar una build:** lanzar una excepción desde `on_line` u `on_step`. `process.stream` ya la trata: termina Podman y la relanza. Comprobado con el `core` actual. Solo actúa cuando llega la siguiente línea, así que puede tardar.
4. **Enter no usa la selección de `DataTable`.** Esa señal salta también al hacer clic en la fila ya seleccionada, y abriría una shell sin querer.
5. **La shell:** `with self.app.suspend():` y dentro `engagements.open_shell(...)`, en el hilo principal. Necesita `TERM` y `COLORTERM`, igual que `cli/main.py`. Dentro del bloque se captura todo, `KeyboardInterrupt` incluido, y el error se muestra al volver. Si devuelve `False`, avisar como el CLI: la sesión se cortó.
6. **Los datos no son markup.** `engagement.yaml` se puede editar desde el contenedor: una descripción con `[red]` se muestra literal. Descripciones, rutas, avisos y errores van con `markup=False` o como `Text`.
7. **La salida de Podman** puede traer secuencias de color: convertirla con `Text.from_ansi`.
8. **Los pasos de la build** no los expone `core` como lista. Para mostrar los pendientes, los cinco nombres se escriben en `tui/build.py`, y un test comprueba que coinciden con los `echo "@hdock …"` del `Containerfile` más `Downloading Kali`. Si llega un paso desconocido, se añade a la lista sin fallar.
9. **No hay porcentaje.** `core` solo sabe en qué paso está.

## 6. Pantallas sin captura

Mismo estilo que los diálogos de la referencia: borde redondeado, título en el borde, botones de una fila, `Esc` cancela.

| Pantalla | Contenido |
|---|---|
| **Build** | Un modo por casilla, de `tools.available_modes()`; si solo hay uno, ya marcado. Texto: `Downloads today's versions. It needs network access and takes a few minutes.` Botones `Build` y `Cancel` |
| **Build fallida** | El panel dice `Failed after 1m 12s` y se despliega solo, para ver la causa |
| **Filtro** | Una línea de texto al final del panel Engagements. Filtra por ID y descripción según se escribe. `Enter` vuelve a la tabla con el filtro puesto; `Esc` lo quita. Con filtro, el título es `Engagements, 2 of 7` |
| **Archivado** | Ruta, SHA-256, aviso de que no está cifrado y lo que no cupo en el zip. Botones `Close` y `Delete the engagement` |
| **Error** | Título `Error`, borde `$error` y el mensaje completo de `HdockError`, que puede tener varias líneas y órdenes para copiar: el texto se tiene que poder seleccionar. Nunca en una notificación |
| **Salir con una build** | `A build is running. Quitting cancels it.` Botones `Quit` y `Keep building`. Tras cerrar la interfaz, escribir `Stopping the build…` mientras acaba |
| **Sin auditorías** | En el panel: `There are no engagements. Press n to create one.` Detalle vacío |
| **Sin imágenes** | En el panel: `There are no images. Press b to build one.` |
| **Host sin preparar** | Si `core` lanza `HostError` al arrancar, diálogo con el mensaje y salir |

Las notificaciones se usan solo para confirmar algo que ha ido bien: `lab-web: running`.

## 7. Tareas

En orden. Cada una es una rama y deja la TUI utilizable.

- [x] **T1 — Base.** `text.py`, comando `hdock tui`, tema, TCSS y pantalla principal con datos reales, de solo lectura. Refresco y tamaños.
  - Decidido (2026-12-24): solo se muestran las teclas que ya funcionan. Cada tarea añade las suyas, también en los textos de «Sin auditorías» y «Sin imágenes».
  - Decidido (2026-12-24): si falla un refresco, el diálogo de error de §6 sale una sola vez. Se conservan los últimos datos y el mismo error no vuelve a salir hasta que un refresco vaya bien.
- [x] **T2 — Arrancar, parar y shell.** Estados intermedios y diálogo de error.
  - Decidido (2026-12-24): si una acción se hizo pero `core` devuelve un aviso, o si la sesión de la shell se cortó, se avisa con una notificación de aviso.
  - Decidido (2026-12-24): al salir con una acción a medias, la interfaz se cierra, la terminal muestra `Finishing: stopping lab-web…` y se espera a que acabe. Si falla, el comando termina con ese error.
  - Las acciones no usan `@work(thread=True)`, sino un hilo propio: al salir, Textual cancela los *workers* cuyo hilo no ha empezado y la acción se perdería. A la build de T4 le pasaría lo mismo.
  - Mientras la shell está abierta, Ctrl+C tiene que recuperar su comportamiento normal: `asyncio` lo captura y cerraría la TUI.
- [ ] **T3 — Crear.**
- [ ] **T4 — Build.** Panel, salida, cancelar y salir a mitad.
- [ ] **T5 — Archivar y borrar.** Todos los casos de §4.
- [ ] **T6 — Filtro, paleta, `usage.md` y `architecture.md`.**

### Aceptación

Con `App.run_test` y `core` simulado, sin Podman:

- [ ] A 120×34, 153×34 y 80×24 no se corta ni se solapa nada, y se parece a las capturas.
- [ ] En cada estado solo aparecen y funcionan sus acciones.
- [ ] El clic en la fila seleccionada no abre la shell; `Enter`, sí.
- [ ] Un refresco conserva la selección aunque aparezca una auditoría antes en la lista.
- [ ] Una descripción `[bold]x[/]` se ve literal.
- [ ] `workspaces.delete` no se llama sin el nombre exacto, y nunca con `mismatched` o `foreign`.
- [ ] Un `HdockError` en cualquier acción muestra su mensaje entero y la TUI sigue funcionando.
- [ ] La build avanza con el hilo principal bloqueado. Salir a mitad la cancela.
- [ ] Los pasos de `tui/build.py` coinciden con el `Containerfile`.
- [ ] La salida del CLI no cambia.
- [ ] El paquete instalado incluye `hdock.tcss`.

A mano, en el equipo real:

- [ ] Abrir una shell, usar `tmux`, cambiar el tamaño de la ventana y salir: la TUI vuelve bien dibujada.
- [ ] Abrir una shell durante una build: al volver, la build ha avanzado.
- [ ] Cancelar una build real no deja procesos de Podman en marcha.
