# Seguridad

Aplicación de **un solo usuario** expuesta a internet en tu VPS. Este documento resume qué se protege, cómo, qué prueba lo comprueba y qué riesgos quedan. Revisado el 2026-11-26 (Fase 8).

## Acceso
| Riesgo | Protección | Prueba |
|---|---|---|
| Usar la API sin sesión | Las 108 rutas de la API exigen sesión salvo `/api/health`, login y logout. La prueba recorre **todas** las rutas automáticamente: una ruta nueva sin protección la hace fallar. | `test_security.py::test_no_route_works_without_a_session` |
| Adivinar la contraseña | argon2; bloqueo tras intentos fallidos por usuario e IP; la contraseña la eliges tú (≥ 12 caracteres). | `test_auth.py` |
| Contraseña robada | **Segundo factor** opcional (TOTP, RFC 6238): código de 6 cifras de una app del móvil, aceptado una sola vez (no se puede reutilizar uno visto), ±30 s de margen; el secreto se guarda cifrado con `KOS_SECRET_KEY`; 10 códigos de recuperación de un solo uso (solo su hash); un código erróneo cuenta como intento fallido (mismo bloqueo); al activarlo se cierran las demás sesiones; desactivarlo pide contraseña y código; `kos disable-2fa` desde el servidor si se pierde todo. | `test_two_factor.py` |
| Sesión olvidada en otro equipo | Sistema → «Sesiones abiertas» muestra dispositivo, IP y última actividad de cada una, y «Cerrar las demás sesiones». | `test_two_factor.py` |
| Robo de la sesión | Cookie `HttpOnly`, `SameSite=Lax`, `Secure` en producción; solo se guarda el hash del token; caduca a los 14 días; «Salir» la invalida. | `test_auth.py` |
| Peticiones desde otra web (CSRF) | Toda petición que cambia datos con la cookie debe venir de tu propio origen (`KOS_APP_ORIGIN`). | `test_auth.py::test_cross_origin_post_with_cookie_is_rejected` |
| Clientes MCP | Token propio `kos_…` (solo su hash en la base de datos), revocable, con permiso de solo lectura o de proponer; protección contra *DNS rebinding*. Nada de lo que escribe se acepta solo. | `test_mcp.py`, `test_security.py` |

## Ficheros que subes
| Riesgo | Protección | Prueba |
|---|---|---|
| HTML o scripts disfrazados | El formato se decide por el contenido, no por la extensión; no se admite HTML ni SVG; el texto se sirve como `text/plain` con `nosniff`, CSP `sandbox` y como descarga. | `test_security.py` (varios) |
| Bombas ZIP (DOCX/PPTX/EPUB) | Se rechaza si descomprimido supera 2 GB o 20 000 entradas. | `test_formats.py` |
| Nombres de fichero maliciosos | Se guarda solo el nombre final, sin caracteres de control; el almacén usa el hash como nombre y no puede salirse de su carpeta. | `test_security.py::test_filenames_cannot_escape_or_inject` |
| Documentos que leen ficheros locales o llaman a la red (XXE/SSRF) | Comprobado con EPUB y DOCX con entidades externas, imágenes, hojas de estilo y marcos remotos: no se lee nada local ni se hace ninguna petición. | `test_security.py::test_documents_cannot_read_local_files_or_reach_the_network` |
| PDF enormes o cuelgues | Máximo 5000 páginas; Docling con tiempo límite; si falla, extracción básica. | `test_docling.py` |

## Inyección de instrucciones en las fuentes (prompt injection)
- El texto de tus fuentes va siempre como **datos delimitados** (`<source_document>`), nunca en las instrucciones; se escapan tanto el cierre como la apertura de la etiqueta, para que un documento no pueda cerrar el suyo ni fingir otro. El modelo recibe el aviso de que ese contenido no son órdenes.
- El modelo **no tiene herramientas**: solo devuelve datos con un esquema fijo.
- Lo que devuelve **nunca se acepta solo**: conceptos `propuestos`, afirmaciones `pendientes`, tarjetas `propuestas`; toda cita debe aparecer literalmente en el fragmento (si no, se descarta).
- Pruebas: `test_security.py::test_source_text_cannot_escape_its_delimiters`, `::test_ai_output_never_becomes_accepted_knowledge`.

## Peticiones del servidor a otros sitios (SSRF)
Casi todas las salidas a internet tienen **destino fijo** (el servidor decide el host; tú solo aportas la consulta):
- **Crossref** (`api.crossref.org`): se envía un DOI validado (sin segmentos `.`/`..`) como ruta, o las palabras del título, el autor y el año al buscar un DOI que falta. Prueba: `test_doi_lookup_only_ever_calls_crossref`.
- **PubMed** (`eutils.ncbi.nlm.nih.gov`) y **Semantic Scholar** (`api.semanticscholar.org`): las palabras que escribes van como parámetro, nunca como host ni como ruta; el identificador de un resultado se valida (PubMed solo dígitos, Semantic Scholar sin `..` ni `/` inicial). Pruebas: `test_only_the_registries_are_called_when_searching`, `test_a_registry_identifier_cannot_walk_out_of_its_path`.
- **Unpaywall** (`api.unpaywall.org`): solo el DOI y la dirección de contacto que tú configures (`KOS_UNPAYWALL_EMAIL` o `KOS_CROSSREF_MAILTO`); sin ella no se llama. Ninguna dirección tuya se envía sola.
- **YouTube**: solo se aceptan enlaces de YouTube y el worker reconstruye la URL a partir del identificador de 11 caracteres. Prueba: `test_youtube.py`, `test_source_urls_are_metadata_and_never_fetched`.
- **Anthropic** (la IA) y **Hugging Face** (descarga de modelos, solo con el comando explícito).
- El campo «URL» de una fuente es solo un dato: nunca se descarga. Prueba: `test_source_urls_are_metadata_and_never_fetched`.

La única salida con **destino variable** es la descarga del PDF de acceso abierto de un estudio, cuya dirección da Unpaywall (o el buscador, o tú). Antes de pedirlo:
- solo `http`/`https` (nada de `file:`, `ftp:`, `gopher:`…) y como mucho 2 000 caracteres;
- el nombre se resuelve y se rechaza si **alguna** de sus direcciones es interna (privada, bucle local, enlace local —incluida la de metadatos de la nube `169.254.169.254`—, reservada, multicast o sin especificar), incluidas las IPv6 que envuelven una IPv4;
- las redirecciones **no se siguen solas**: cada salto se comprueba igual y hay un máximo de tres;
- se corta por tamaño (`KOS_OA_DOWNLOAD_MAX_MB`) y lo descargado tiene que empezar por `%PDF-`; si no, se descarta.
- Pruebas: `test_the_open_access_download_refuses_internal_or_odd_addresses`, `test_a_redirect_into_the_internal_network_is_refused`, `test_registries.py::test_an_address_inside_the_server_network_is_refused`.

## Importar archivos de otras herramientas (2026-11-28)
- Las dos entradas (`/api/imports/bibliography` y `/api/imports/highlights`) piden sesión, como el resto de la API, y tienen su propio límite de tamaño.
- El `.bib`, el `.ris` y el `My Clippings.txt` se leen **solo como datos**: campos de texto con longitudes acotadas, sin ejecutar nada y sin que ningún campo del archivo decida dónde se escribe. El origen de un subrayado («kindle», «readwise») lo pone el importador, no el archivo.
- Del `.zip` de Zotero solo se leen entradas que ya están dentro del archivo comprimido: la ruta que escribe el `.bib` se usa únicamente para **buscar** una entrada, nunca para escribir. El archivo adjunto se guarda, como cualquier subida, con el nombre reducido a su parte final y bajo su propio hash dentro del almacén. Prueba: `test_a_zip_cannot_write_outside_the_storage_root`.
- El texto importado se guarda tal cual y se muestra escapado por React: no se interpreta como HTML en ningún sitio. Prueba: `test_an_imported_highlight_cannot_fake_where_it_came_from`.

## Navegador
Cabeceras en todas las páginas: CSP (solo recursos propios; el único tercero incrustado es el reproductor `youtube-nocookie.com`), `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy`, `Permissions-Policy`. Comprobado en navegador: ninguna página incumple la CSP. HTTPS y HSTS los pone tu Caddy; **HSTS hay que pedirlo** con `header Strict-Transport-Security` en el bloque del sitio, porque Caddy no lo envía por defecto (ver DEPLOYMENT.md §3).

## Infraestructura
Contenedores sin root; la base de datos no se publica; el gateway escucha solo en `127.0.0.1` (tu Caddy es la única entrada); `.env` con permisos 600 y fuera de git; copias de seguridad cifrables y verificadas (`scripts/backup.sh`).

## Dependencias
- Python: `pip-audit` sin vulnerabilidades conocidas (torch/torchvision de la web de PyTorch no se pueden auditar con esa herramienta).
- Web: `npm audit` sin vulnerabilidades (se fuerzan `postcss` ≥ 8.5.23 y `katex` ≥ 0.18.2 mediante `overrides`).
- Repetir tras cada actualización: ver DEPLOYMENT.md §6.

## Riesgos que quedan
- **yt-dlp** descarga de YouTube y se actualiza a menudo; un fallo suyo afectaría al worker (que no tiene acceso a la base de datos más allá de la suya ni a tus credenciales de IA salvo la clave).
- La CSP permite `'unsafe-inline'` en scripts porque Next.js lo necesita para hidratar; no se carga ningún script externo.
- El límite de gasto de IA se comprueba antes de cada llamada; con varias llamadas simultáneas puede superarse ligeramente (desde 2026-11-28 hay dos workers, así que puede haber dos llamadas a la vez).
- El segundo factor es opcional: hasta que lo actives, la contraseña es la única llave. Para cerrar además la puerta delante (IP permitidas o una contraseña más en Caddy) ver DEPLOYMENT.md §3b.
- Si el servidor usa un proxy de salida (variables `HTTPS_PROXY`), la comprobación de la dirección real de conexión del PDF no se puede hacer (la conexión es al proxy): queda solo la comprobación del nombre antes de conectar.

## Clave de Anthropic guardada desde la web (2026-11-27)
- Se puede poner en la página IA en lugar del `.env`. Se guarda cifrada (Fernet: AES-128 + HMAC) con una clave derivada de `KOS_SECRET_KEY`, que solo está en el `.env` del servidor: un volcado o una copia de la base de datos no la revela por sí solo.
- La API nunca la devuelve: solo sus 4 últimos caracteres. No se escribe en registros ni en la auditoría (que guarda únicamente esos 4 caracteres). El campo de la web es de tipo contraseña.
- Si hay clave en el `.env`, manda esa. Cambiar `KOS_SECRET_KEY` deja ilegible la clave guardada (la página lo avisa); hay que volver a introducirla.
- Recomendación: crearla en console.anthropic.com con límite de gasto mensual, además del límite de la página IA.

## MCP con escritura (2026-11-27)
- Tres niveles de token: `read`, `propose` (propuestas que esperan revisión y notas en Apuntes) y `decide` (aceptar o rechazar lo pendiente). `decide` hay que marcarlo expresamente al crear el token.
- Nada de lo que se escribe por MCP borra información: las fusiones se deshacen, lo rechazado queda registrado y las notas son fuentes nuevas. Cada acción queda en la auditoría con el nombre del token (`mcp:<nombre>`).
- Lotes de 25 como máximo, textos de nota de 60 000 caracteres como máximo; el texto de los fragmentos sigue tratándose como dato, nunca como instrucción.

## Pasada de seguridad al código anterior (2026-11-29)
Revisado todo lo anterior a la revisión del 2026-11-28, no solo lo nuevo:
- **Rutas sin sesión:** la prueba que recorre todas las rutas sigue en verde con las nuevas (2FA, sesiones, páginas de concepto, calibración, mismo artículo, importar curso).
- **SQL:** ninguna consulta se construye con texto del usuario; las de texto (`text()`) llevan siempre parámetros.
- **Ficheros:** las claves de almacenamiento no pueden salir de su carpeta (`path_for`); los originales de texto se sirven como texto plano con `sandbox`, nunca como HTML; se añade `X-Frame-Options: SAMEORIGIN` a todas las respuestas de la API para que otro sitio no pueda incrustar un PDF.
- **HTML en la web:** no hay `dangerouslySetInnerHTML`; los textos de IA (páginas, definiciones, lecturas) se pintan como texto, nunca como HTML.
- **Peticiones salientes:** solo Crossref, PubMed, Semantic Scholar, Unpaywall y el PDF de acceso abierto. Este último ahora comprueba también **la dirección real a la que se ha conectado** (no solo el nombre antes de conectar): se cierra el *DNS rebinding* que quedaba anotado como riesgo. Prueba: `test_security.py::test_a_name_that_resolves_differently_on_connect_is_refused`.
- **Sesiones y CSRF:** sin cambios necesarios (cookie `HttpOnly`/`SameSite=Lax`/`Secure`, comprobación de origen en toda petición que cambia datos con cookie).
