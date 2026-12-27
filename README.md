## 📱 Conecta conmigo

[![Sitio Web](https://img.shields.io/badge/Sitio_Web-000000?style=for-the-badge&logo=google-chrome&logoColor=white)](https://pdf-studio-pro-lts.up.railway.app)
# PDF Studio Pro — Editor y Automatizador Web de PDFs

Aplicación web autocontenida desarrollada en **Python (FastAPI + PyMuPDF)** diseñada para editar textos en archivos PDF operativos (como etiquetas logísticas, guías de envío y documentos generados por ERP/SAP), adaptar su formato físico de página, realizar reemplazos masivos en todas las páginas, generar series automáticas de cajas e imprimir el documento final sin dañar códigos QR ni bordes.

---

## Características Principales

* **Edición visual no destructiva:** Modifica cualquier texto manteniendo intactos los códigos QR, imágenes y líneas vectoriales de tabla.
* **Inserción libre de texto:** Agrega datos en campos en blanco (como *Guía*, *Paquetería*, *Flete* u *Orden de compra*).
* **Reemplazo en todas las páginas:** Sustituye textos específicos en todo el documento (con tolerancia inteligente de espacios, por ejemplo `"/ 5"` y `"/5"`).
* **Formato de página e impresión exacto:** Detecta espacio en blanco sobrante (como etiquetas SAP ubicadas en una esquina de una hoja Carta) y adapta todas las páginas de forma vectorial a **recorte exacto**, **Etiqueta 4" × 6"**, **100 × 150 mm**, **Carta**, **A4** o **medidas personalizadas**, respetando el formato tanto al guardar como al imprimir.
* **Serie automática de cajas:** Detecta contadores como `1 DE 4` y genera un PDF multipágina (`1 DE 4`, `2 DE 4`, `3 DE 4`, `4 DE 4`) listo para imprimir.
* **Impresión directa y descarga:** Incrusta preferencias nativas de impresión (`/PrintScaling /None` y `/PickTrayByPDFSize true`) en el PDF final.
* **API de automatización (Headless):** Endpoint REST `/api/automate/edit` y exportación de recetas JSON para integrar con scripts o sistemas ERP.

---

## Sección 1: Requisitos Previos

Antes de iniciar, asegúrate de contar con lo siguiente en tu equipo:

1. **Python 3.10 o superior** instalado y agregado a las variables de entorno (`PATH`).
   * Puedes verificar tu versión abriendo una terminal y ejecutando:
     ```bash
     python --version
     ```
2. **Navegador web moderno** (Google Chrome, Microsoft Edge, Firefox o Brave).
3. El archivo principal del proyecto: **`pdf_editor_app.py`**.

---

## Sección 2: Instalación y Configuración del Entorno

Sigue estos pasos para aislar las dependencias del proyecto en un entorno virtual limpio.

### Paso 1: Crear la carpeta del proyecto
Crea una carpeta (por ejemplo `editor_pdf_web`), coloca dentro el archivo `pdf_editor_app.py` y abre una terminal dentro de esa ruta:

```bash
mkdir editor_pdf_web
cd editor_pdf_web
```

### Paso 2: Crear el entorno virtual
```bash
python -m venv venv
```

### Paso 3: Activar el entorno virtual
Elige el comando según tu sistema operativo y terminal:

* **Windows (PowerShell):**
  ```powershell
  .\venv\Scripts\Activate.ps1
  ```
  > *Nota:* Si PowerShell bloquea la ejecución de scripts, ejecuta primero `Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser` y vuelve a intentar.

* **Windows (Símbolo del sistema / CMD):**
  ```cmd
  venv\Scripts\activate.bat
  ```

* **macOS / Linux:**
  ```bash
  source venv/bin/activate
  ```

Cuando el entorno esté activo, verás `(venv)` al principio de la línea de tu terminal.

### Paso 4: Instalar las dependencias necesarias
```bash
pip install fastapi uvicorn pymupdf python-multipart
```

---

## Sección 3: Ejecución de la Aplicación

### Opción A: Ejecución recomendada (detección automática de puerto)
Ejecuta el script directamente con Python:

```bash
python pdf_editor_app.py
```

* Por defecto iniciará en el puerto **`8000`**.
* Si el puerto `8000` ya está en uso, el script buscará automáticamente el siguiente puerto libre (por ejemplo `8001`) y te mostrará la URL exacta en consola.
* También puedes indicar un puerto preferido usando la variable de entorno `PORT`:
  * **Windows (PowerShell):** `$env:PORT=8080; python pdf_editor_app.py`
  * **macOS / Linux:** `PORT=8080 python pdf_editor_app.py`

### Opción B: Ejecución en modo desarrollo (con recarga automática)
```bash
uvicorn pdf_editor_app:app --host 0.0.0.0 --port 8000 --reload
```

### Acceso a la aplicación
Una vez iniciado el servidor, abre tu navegador en:

* **Editor Web:** `http://localhost:8000` *(o el puerto que indique la consola)*
* **Documentación interactiva de la API (Swagger):** `http://localhost:8000/docs`
* **Acceso desde otra PC en la misma red local:** `http://<IP_DE_TU_EQUIPO>:8000`

> Para detener el servidor en cualquier momento, presiona **`Ctrl + C`** en la terminal.

---


### Paso 1: Probar el lanzador
1. Haz doble clic sobre `iniciar_editor_pdf.bat`.
2. Se abrirá una ventana de consola indicando que el servidor está en ejecución y, tras 2 segundos, se abrirá automáticamente tu navegador web con el editor listo para usar.
3. **Importante:** Mantén abierta la ventana negra mientras editas tus PDFs. Cuando termines de trabajar, simplemente ciérrala (o presiona `Ctrl + C`) para apagar el servidor.

> *Nota sobre puertos:* Si el puerto `8000` ya estaba ocupado por otro programa, revisa la URL que aparece en la ventana negra (por ejemplo `http://localhost:8001`) y ábrela en el navegador.

### Paso 2: Crear un acceso directo en el Escritorio
1. Haz **clic derecho** sobre el archivo `iniciar_editor_pdf.bat`.
2. Selecciona **Mostrar más opciones** *(en Windows 11)* → **Enviar a** → **Escritorio (crear acceso directo)**.
3. *(Opcional)* Cambia el nombre y el ícono del acceso directo para identificarlo más rápido:
   * Haz clic derecho sobre el nuevo acceso directo en el Escritorio y elige **Cambiar nombre** (por ejemplo, **`PDF Studio Pro`**).
   * Haz clic derecho → **Propiedades** → pestaña **Acceso directo** → botón **Cambiar icono...** → elige un ícono de documento o impresora y presiona **Aceptar**.

---

## Sección 5: Guía de Uso Paso a Paso (Interfaz Web)

### 5.1 Cargar un archivo PDF
1. Arrastra tu archivo `.pdf` (máximo 25 MB) hacia el recuadro punteado central o haz clic en **Seleccionar archivo PDF**.
2. La aplicación analizará el documento, dibujará recuadros punteados sobre cada línea editable y te mostrará las dimensiones reales de la hoja y del contenido.

### 5.2 Adaptar el formato de página (para guardar e imprimir correctamente)
Si tu PDF viene de SAP/ERP con una etiqueta en la esquina superior izquierda de una hoja Carta:
1. Verás un aviso automático superior con accesos rápidos, o puedes abrir la pestaña **Formato** en el panel derecho.
2. Elige el modo que necesitas:
   * **Auto-recortar al tamaño real del contenido:** Elimina todo el espacio en blanco sobrante y ajusta las dimensiones exactas del PDF al tamaño real de la etiqueta.
   * **Adaptar a formato estándar:** Escala proporcionalmente y centra el contenido (sin perder calidad vectorial) en **Etiqueta 4" × 6"**, **100 × 150 mm**, **Media Carta**, **Carta**, **A4** u **Oficio**.
   * **Tamaño personalizado:** Define el **Ancho** y **Alto** exactos en milímetros y el margen deseado.
3. Haz clic en **Aplicar formato a todas las páginas**. Este tamaño físico se respetará tanto al usar **Descargar** como al presionar **Imprimir PDF**.

### 5.3 Editar texto existente (protegiendo QR y bordes)
1. Asegúrate de tener activo el botón **Editar Texto** en la barra superior.
2. Haz clic directamente sobre el texto que deseas modificar en la vista previa (o búscalo en la pestaña **Campos** del panel derecho).
3. En el panel derecho (**Editor**):
   * Modifica el contenido en **Nuevo texto** *(déjalo vacío si deseas borrar ese texto)*.
   * Ajusta **Tipografía**, **Tamaño (pt)**, **Color** o la posición fina con **Ajuste X / Ajuste Y** si lo necesitas.
   * Marca **Aplicar este cambio en todas las páginas** si deseas que esa misma corrección se replique en todo el documento.
4. Haz clic en **Aplicar cambio y actualizar vista previa**.

### 5.4 Agregar texto en campos vacíos
Ideal para llenar espacios en blanco como *Guía*, *Paquetería*, *Flete* u *Observaciones*:
1. Haz clic en **Agregar Texto** en la barra superior (el cursor cambiará a una cruz).
2. Haz clic exactamente en el espacio vacío del PDF donde quieres escribir.
3. Escribe el texto en el panel derecho, ajusta fuente/tamaño y haz clic en **Aplicar cambio y actualizar vista previa**.

### 5.5 Reemplazar un texto específico en todas las páginas
Ideal para actualizar leyendas, avisos legales o números de póliza en documentos multipágina:
1. Abre la pestaña **Automatizar** en el panel derecho.
2. En la tarjeta **Reemplazar en Todas las Páginas**:
   * Escribe o pega el texto original en **Texto a buscar** (ejemplo: `ESCRIBE EL TEXTO QUE VAS A REEMPLAZAR AQUI`), o usa el botón **Usar texto seleccionado** si ya diste clic sobre él.
   * Escribe el texto sustituto en **Nuevo texto de reemplazo** *(o déjalo en blanco para eliminarlo de todas las páginas)*.
   * Mantén activas las opciones **Conservar fuente, tamaño y color originales** y **Tolerar espacios** (esto permite que `CONCIDIR SIMBOLO` coincida aunque en el PDF aparezca sin espacios como `SIN ESPACIO`).
3. Haz clic en **Aplicar en todas las páginas**. La notificación te indicará cuántas coincidencias fueron actualizadas.

### 5.6 Generar serie automática de cajas (`1 DE 4` → `4 DE 4`)
1. Realiza primero todas las ediciones que apliquen a la etiqueta (datos de envío, póliza, guía, etc.).
2. Ve a la pestaña **Automatizar** y ubica la tarjeta **Serie Automática de Cajas**.
3. El sistema detectará automáticamente campos como `1 DE 4`. Ajusta **Caja inicial**, **Total de cajas** y la **Plantilla de texto** (`{current} DE {total}`).
4. Haz clic en **Generar PDF Multipágina de Cajas**.

### 5.7 Imprimir, ver o descargar el PDF final
* **Imprimir PDF:** Haz clic en el botón verde **Imprimir PDF**. En el diálogo de impresión, selecciona el tamaño de papel correspondiente al formato configurado y deja **Escala: Predeterminado / 100%**.
* **Ver PDF:** Abre el documento generado en una pestaña limpia del navegador para inspección rápida o impresión nativa (`Ctrl + P`).
* **Descargar:** Guarda el archivo final con el prefijo `EDITADO_` respetando el tamaño físico configurado.
* **Deshacer:** En la pestaña **Editor**, debajo de **Cambios aplicados**, puedes eliminar un cambio individual con el botón `×` o restaurar todo al archivo original con **Restablecer todo**.

---

## Sección 6: Automatización mediante API REST (Sin Interfaz Web)

Para integrar el editor con scripts de Python, tareas programadas o un ERP, utiliza el endpoint `POST /api/automate/edit`.

### Paso 1: Exportar tu receta de cambios (opcional)
Desde la pestaña **Automatizar**, haz clic en **Descargar Receta JSON** o **Copiar cURL** para obtener la estructura exacta de tus ediciones y formato de página actuales.

### Paso 2: Ejemplo de automatización con `curl`
El siguiente ejemplo reemplaza la póliza en todas las páginas y adapta automáticamente todas las hojas a **Etiqueta 4" × 6"** eliminando el espacio sobrante:

```bash
curl -X POST "http://localhost:8001/api/automate/edit" \
  -F "file=@documento_original.pdf" \
  -F 'edits_json=[{"type":"replace_all","original_text":"ESCRIBE EL TEXTO ORIGINAL","new_text":"NUEVO TEXTO QUE SE REEMPLAZARA","flexible_spaces":true,"use_original_style":true}]' \
  -F 'page_format_json={"mode":"preset","preset":"label_4x6","margin_mm":4,"crop_whitespace":true}' \
  --output documento_automatizado.pdf
```

---

## Sección 7: Solución de Problemas Comunes

| Problema | Causa probable | Solución |
| :--- | :--- | :--- |
| **La etiqueta se imprime pequeña en una esquina de la hoja** | El PDF original de SAP tiene tamaño Carta pero el contenido solo usa el cuadrante superior izquierdo. | Usa el botón **Recortar a etiqueta exacta**, **Etiqueta 4" × 6"** o **Adaptar a Carta** en la pestaña **Formato** antes de guardar o imprimir. |
| **`[WinError 10048]` puerto ocupado** | Ya existe otra instancia del servidor usando el puerto `8000`. | Ejecuta con `python pdf_editor_app.py` (cambia de puerto automáticamente), usa `uvicorn pdf_editor_app:app --port 8001`, o cierra el proceso previo con `Ctrl + C`. |
| **El archivo `.bat` se abre como texto en lugar de ejecutarse** | El Bloc de notas lo guardó con doble extensión (`.bat.txt`). | Activa "Extensiones de nombre de archivo" en el Explorador de Windows y renómbralo quitando el `.txt` final. |
| **`ModuleNotFoundError: No module named 'fitz'`** | El entorno virtual no está activo o falta PyMuPDF. | Activa `venv` y ejecuta `pip install pymupdf`. |
| **El texto queda ligeramente arriba o abajo** | Diferencia de métrica entre la fuente original incrustada y la fuente Base-14. | Usa los campos **Ajuste X (pt)** y **Ajuste Y (pt)** en el panel Editor. |
| **Se ve texto antiguo detrás en un PDF escaneado** | El documento es una imagen escaneada en lugar de texto vectorial puro. | Marca la casilla **Cubrir fondo con blanco** antes de aplicar el cambio. |
| **Error `La sesión no existe o ha expirado`** | El servidor se reinició o pasaron más de 2 horas de inactividad. | Haz clic en **Cambiar PDF** y vuelve a cargar el documento. |
