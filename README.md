# Sistema de Talleres Culturales UPIICSA (Flask + MongoDB Atlas + Redis Cloud + face-api.js)

Aplicación web modular con vistas de **Alumno**, **Profesor** y **Administrador**, flujo de **Código QR dinámico -> Reconocimiento Facial en navegador (face-api.js)**, persistencia documental en **MongoDB Atlas** y caché/mensajería en tiempo real con **Redis Cloud**.

## Tecnologías principales

* **Backend y Vistas:** Python (Flask), HTML5 y Jinja2.
* **Base de Datos Documental:** MongoDB Atlas (`USERS_DB`, `INSCRIPTIONS_DB`, `BIOMETRICS_DB`).
* **Caché y Mensajería en Vivo:** Redis Cloud (control atómico de cupos, vigencia TTL de códigos QR y avisos globales por Pub/Sub).
* **Reconocimiento Facial:** `face-api.js` ejecutándose en el navegador (almacena únicamente un vector numérico de 128 dimensiones de ~1.6 KB por alumno, sin guardar fotografías).

## 1. Instalación rápida

1. Clona este repositorio y ábrelo en VS Code o PowerShell:
   ```powershell
   git clone [https://github.com/Theghost1229/Proyecto-culturales-NOsql.git](https://github.com/Theghost1229/Proyecto-culturales-NOsql.git)
   cd Proyecto-culturales-NOsqlInstala las dependencias:

PowerShell
pip install -r requirements.txt
Crea tu archivo .env a partir de la plantilla:

PowerShell
copy .env.example .env
Abre .env y configura tus variables de entorno (nunca subas tu .env real a GitHub):

MONGO_URI: cadena de conexión de tu clúster en MongoDB Atlas.

FLASK_SECRET_KEY: clave secreta para cifrar las sesiones de Flask.

REDIS_URL: URL de conexión de Redis Cloud en formato redis://default:<password>@<endpoint>:<puerto> (opcional; si no se configura, el sistema usa respaldo atómico directo en MongoDB Atlas).

BASE_URL: dejar vacía para pruebas locales en 127.0.0.1:5000, o colocar la URL HTTPS de ngrok sin barra final para pruebas en celular.

2. Inicializar base de datos en MongoDB Atlas
Ejecuta una sola vez:

PowerShell
python setup_db.py
Esto creará automáticamente:

USERS_DB.admins con el usuario inicial ADMIN-001 / contraseña admin123.

INSCRIPTIONS_DB.talleres con los 13 talleres culturales de UPIICSA.

3. Ejecutar la aplicación
PowerShell
python app.py
Abre http://127.0.0.1:5000 en tu navegador.

4. Pruebas desde celular con código QR (opcional)
Los navegadores móviles requieren HTTPS para abrir la cámara al escanear el QR:

Ejecuta en una segunda terminal:

PowerShell
ngrok http 5000
Copia la dirección https://...ngrok-free.app en la variable BASE_URL de tu .env.

Reinicia python app.py y genera un nuevo código QR desde el panel del profesor.
