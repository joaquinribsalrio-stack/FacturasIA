# Facturas IA · Proveedores → ERP

Lee facturas de proveedores (PDF o fotos) con inteligencia artificial (OpenAI) y las carga en el ERP
(https://erpribs.netlify.app/), manejando el navegador igual que una persona. Trabaja siempre sobre el
ERP real: no tiene modo de prueba.

## Primer uso

1. Abrí **FacturasIA.exe** y apretá **Iniciar**.
2. La primera vez pide los datos (después quedan guardados):
   - **Usuario y clave del ERP**: los mismos con los que entrás al ERP.
   - **Responsable de recepción** (opcional): si está vacío, figura el usuario.
   - **Clave de OpenAI**: se crea en platform.openai.com › API keys (empieza con `sk-`).
     La cuenta tiene que tener saldo. Con **Probar conexión** se verifica que funcione.
   - **Modelo**: `gpt-5-mini` (recomendado). `gpt-5-nano` es más barato pero se equivoca más.
3. Entra al ERP y trae proveedores, productos y órdenes de compra.

## Uso diario

1. **Iniciar**.
2. **📂 Agregar facturas**: elegí una o varias (PDF o fotos). La IA las lee en segundo plano
   (unos segundos cada una). Para una factura en varias hojas: **📑 Factura en varias hojas**.
3. Revisá cada factura en el detalle de abajo:
   - **Proveedor ERP** (se propone por CUIT) o **Nuevo proveedor…**
   - **Centro** (se propone según a nombre de quién está la factura).
   - **Producto de cada ítem**: doble clic para elegir uno existente o dar de alta uno nuevo.
   - Si la IA leyó algo mal: **🤖 Volver a leer**.
4. **Cargar hasta** (abajo). Viene en **Solo la orden**:
   - **Solo la orden**: emite la OC y nada más.
   - **Orden y recepción** / **Hasta la factura**: avanza más etapas.
   - **Factura y pago**: también registra la orden de pago (aparecen medio, fecha y Nº de operación).
   Más adelante, al cargar la misma factura hasta otra etapa, se completa **esa misma OC** (no se duplica).
5. **▶ Cargar facturas listas**: muestra un resumen para confirmar y carga. Al terminar revisa en la base
   del ERP que cada una haya quedado bien y vuelve a intentar las que fallaron.

**Descuentos:** la IA reconoce las bonificaciones de cada renglón y los descuentos sobre el total (al pie,
en % o en pesos, o como renglón «Descuento»). El descuento general se reparte entre los ítems en proporción a
su importe, así la OC queda con los precios ya descontados y suma lo mismo que el neto de la factura. En el
detalle se ve en la columna **Desc.** y en el renglón de importes.

**Nota de la OC:** cada OC queda con la nota `CARGADO CON AUTOCARGA, ORDEN: F1a2b3c4d, OPERADOR: USUARIO`
(el usuario del ERP de Configuración).
El número de ORDEN es fijo para esa factura: con él la app reconoce la OC y nunca la duplica.

**QR de ARCA:** si la factura no tiene QR, o el QR dice otro monto, no se bloquea: se avisa en el resumen
y, si confirmás, se carga igual.

**Costo:** cada factura leída con `gpt-5-mini` cuesta alrededor de medio centavo de dólar. La imagen de
la factura se manda a OpenAI.

## Google Drive (opcional): facturas escaneadas

Las facturas que escaneás (por ejemplo con el escáner de la app de Drive del celular) se guardan en la carpeta
**Por cargar** de tu Drive. En FacturasIA, **☁ Desde Drive** muestra las dos carpetas (**Por cargar** y
**Cargadas**). Elegís cuáles agregar y, cuando una queda cargada en el ERP, su archivo pasa solo a **Cargadas**.

### Conectarlo (una sola vez, unos 15 minutos)

1. Entrá a **console.cloud.google.com** con tu cuenta de Google y creá un proyecto (por ejemplo «FacturasIA»).
2. **APIs y servicios › Biblioteca**: buscá **Google Drive API** y apretá **Habilitar**.
3. **APIs y servicios › Pantalla de consentimiento de OAuth** (o **Google Auth Platform**):
   - Tipo de usuario **Externo**. Nombre de la app: FacturasIA. Tu email como contacto.
   - En **Usuarios de prueba** agregá tu email.
   - Después apretá **Publicar app** (pasa a «En producción»). Si queda «En prueba», Google pide volver a
     conectar cada 7 días.
4. **APIs y servicios › Credenciales › Crear credenciales › ID de cliente de OAuth**:
   tipo **App de escritorio**, nombre FacturasIA → **Crear** → **Descargar JSON**.
5. En FacturasIA: **⚙ Configuración › Google Drive**:
   1. **Cargar archivo…** y elegí el JSON que descargaste.
   2. **Conectar con Google**: se abre el navegador. Elegí tu cuenta. Aparece «Google no verificó esta app»:
      **Configuración avanzada › Ir a FacturasIA (no seguro)** → **Continuar** (es tu propia app).
   3. Abrí la carpeta de Drive donde van las facturas, copiá el link de la barra del navegador, pegalo en
      **Carpeta** y apretá **Usar esta carpeta**. Adentro se crean (o se usan) «Por cargar» y «Cargadas».

Las facturas bajadas quedan copiadas en `drive_descargas/`. El permiso se puede quitar cuando quieras en
myaccount.google.com › Seguridad › Apps con acceso a tu cuenta.

## Recepciones (pestaña 📦 Recepciones)

Muestra las OC del ERP con mercadería por recibir (sin recepción o con recepción parcial).

1. Elegí la OC (podés buscar por proveedor, número o producto, y filtrar por centro).
2. En **Qué llegó** viene puesto *todo lo pendiente*. Si llegó menos de algo, doble clic en ese producto y
   poné la cantidad (o **Nada** y cargás solo lo que vino).
3. Fecha, lote (opcional) y **📎 Remito…** (foto o PDF). Sin remito se adjunta una hoja que lo aclara,
   porque el ERP lo exige.
4. **➕ Agregar a la lista**. La lista queda guardada aunque cierres el programa.
   **Varias entregas (varios remitos):** cada entrega lleva su remito. Si cambiás una cantidad (llegó menos, o
   más de lo pedido), el programa te pide el remito de esa entrega en el momento y aparece
   **➕ Agregar y cargar otro remito**: agrega esta entrega y deja la misma OC lista para la siguiente (con lo
   que falta) y te pide su remito. Las entregas de una OC se cargan en orden, cada una con su archivo.
5. **▶ Recepcionar todas**: las carga en el ERP una por una (con barra de progreso) y revisa en la base que
   hayan quedado. Si una falla, queda en la lista; al reintentarla se recibe solo lo que falte, nunca dos veces.

## Actualizaciones y contador (GitHub)

FacturasIA se actualiza solo desde el repositorio privado `joaquinribsalrio-stack/FacturasIA`:

- **⚙ Configuración › Actualizar › Buscar actualización**: si hay una versión nueva, la baja, cierra el
  programa y lo vuelve a abrir actualizado. La configuración y los datos no se tocan.
- **📊 Uso de la IA** (arriba): facturas leídas, solicitudes a OpenAI (con el costo aproximado) y facturas
  cargadas, por día y por PC. Cada PC sube su contador a GitHub cada 10 minutos y al terminar cada carga.

### Publicar una versión nueva (desde la PC donde se modifica)

1. Subí `VERSION` en `facturas_ia/__init__.py` (por ejemplo, de 1.1.0 a 1.2.0).
2. Opcional: escribí las novedades en `novedades.txt` (se muestran al actualizar).
3. Doble clic en `publicar.bat`: compila, sube el código y publica la versión en GitHub.

Hace falta `github_token.txt` al lado de `build.bat`, con un token *fine-grained* de GitHub con acceso
**solo** al repositorio FacturasIA (permiso *Contents: Read and write*). Al compilar se mete adentro del
.exe, así las otras PCs no configuran nada. No se sube al repositorio.

## Archivos (al lado del .exe)

| Archivo | Qué es |
|---|---|
| `config.json` | Usuario y clave del ERP, clave de OpenAI y permiso de Google Drive (texto plano: no lo compartas) |
| `facturas_aprendidas.json` | Proveedor, productos y centros que ya confirmaste |
| `estado_cargas.json` | Registro de cargas |
| `logs/`, `capturas/` | Detalle de errores |
| `drive_descargas/` | Copia de las facturas bajadas de Drive |
| `contador_local.json` | Contador de uso de esta PC (se sube a GitHub) |

## Regenerar el .exe

Con Python instalado: doble clic en `build.bat`.
