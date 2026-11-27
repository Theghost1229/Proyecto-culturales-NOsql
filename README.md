# Sistema de Talleres Culturales UPIICSA (Flask + MongoDB Atlas + AWS Rekognition)

Aplicación web modular con vistas de **Alumno**, **Profesor**, **Administrador** y flujo de **Código QR -> Reconocimiento Facial (AWS Rekognition)** conectada directamente a tu clúster en MongoDB Atlas.

## 1. Instalación rápida

1. Descomprime esta carpeta y ábrela en VS Code o en tu terminal.
2. Instala las dependencias:
   ```bash
   pip install -r requirements.txt
   ```
3. Copia el archivo `.env.example` y renómbralo a `.env`.
4. Abre `.env` y rellena:
   - `MONGO_URI`: pega tu URI real de Atlas (`angeldhv12_db_user` + tu contraseña).
   - `AWS_ACCESS_KEY_ID` y `AWS_SECRET_ACCESS_KEY`: llaves IAM con permiso `AmazonRekognitionFullAccess`.
   - `REDIS_URL`: opcional (si no tienes Redis instalado, el sistema usa respaldo atómico directo en MongoDB Atlas sin marcar error).

## 2. Inicializar colección `admins` y catálogo de talleres en Atlas

Ejecuta una sola vez:
```bash
python setup_db.py
```
Esto creará automáticamente:
- `USERS_DB.admins` con el usuario inicial **`ADMIN-001`** / contraseña **`admin123`**.
- `INSCRIPTIONS_DB.talleres` con los 13 talleres culturales de UPIICSA.

## 3. Ejecutar la página web

```bash
python app.py
```
Abre en tu navegador: `http://127.0.0.1:5000`

## 4. Probar el escaneo de QR desde el celular

Los navegadores móviles requieren **HTTPS** para activar la cámara en vivo.
- **Opción A (Recomendada para exposición):** Usa [ngrok](https://ngrok.com/) ejecutando `ngrok http 5000`, copia la URL `https://xxxx.ngrok-free.app` en la variable `BASE_URL` de tu `.env` y reinicia `python app.py`. Todos los QR que genere el profesor apuntarán automáticamente a esa URL segura.
- **Opción B (Sin ngrok, en red local):** Si accedes por IP local HTTP, la pantalla de pase de lista incluye el botón **Usar Cámara Nativa** que abre la cámara del teléfono y envía la selfie a AWS Rekognition sin bloqueo del navegador.
