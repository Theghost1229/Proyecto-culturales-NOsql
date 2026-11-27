import os
from datetime import datetime
from dotenv import load_dotenv
from pymongo import MongoClient

load_dotenv()

MONGO_URI = os.getenv("MONGO_URI", "")
if not MONGO_URI:
    raise RuntimeError(
        "Falta la variable MONGO_URI en tu archivo .env. "
        "Copia .env.example a .env y pega tu cadena de conexión de MongoDB Atlas."
    )

client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=8000)

# Bases de datos exactas de tu clúster en MongoDB Atlas
users_db = client["USERS_DB"]
inscriptions_db = client["INSCRIPTIONS_DB"]
biometrics_db = client["BIOMETRICS_DB"]

# Colecciones en USERS_DB
alumnos_col = users_db["alumnos"]
profesores_col = users_db["profesores"]
admins_col = users_db["admins"]

# Colecciones en INSCRIPTIONS_DB
registros_col = inscriptions_db["registros"]
talleres_col = inscriptions_db["talleres"]
sesiones_qr_col = inscriptions_db["sesiones_qr"]
asistencias_col = inscriptions_db["asistencias"]
mensajes_col = inscriptions_db["mensajes"]

# Colección en BIOMETRICS_DB
patrones_col = biometrics_db["patrones"]

CATALOGO_TALLERES_INICIAL = [
    {"nombre": "Baile de salón", "cupo_total": 30, "cupo_disponible": 30, "horario": "Lun y Mié 14:00 - 16:00", "sede": "Explanada Cultural"},
    {"nombre": "Hip hop", "cupo_total": 30, "cupo_disponible": 30, "horario": "Mar y Jue 15:00 - 17:00", "sede": "Salón de Danza 1"},
    {"nombre": "Folklore", "cupo_total": 35, "cupo_disponible": 35, "horario": "Lun y Mié 16:00 - 18:00", "sede": "Auditorio"},
    {"nombre": "Polinesias", "cupo_total": 25, "cupo_disponible": 25, "horario": "Mar y Jue 13:00 - 15:00", "sede": "Salón de Danza 2"},
    {"nombre": "60's", "cupo_total": 25, "cupo_disponible": 25, "horario": "Vie 14:00 - 17:00", "sede": "Salón de Danza 1"},
    {"nombre": "Salsa cubana", "cupo_total": 35, "cupo_disponible": 35, "horario": "Mar y Jue 16:00 - 18:00", "sede": "Explanada Cultural"},
    {"nombre": "Artes plásticas", "cupo_total": 20, "cupo_disponible": 20, "horario": "Lun y Mié 13:00 - 15:00", "sede": "Taller de Arte"},
    {"nombre": "Canto", "cupo_total": 20, "cupo_disponible": 20, "horario": "Mar y Jue 14:00 - 16:00", "sede": "Salón de Música 1"},
    {"nombre": "Piano", "cupo_total": 15, "cupo_disponible": 15, "horario": "Lun y Mié 15:00 - 17:00", "sede": "Salón de Música 2"},
    {"nombre": "Guitarra", "cupo_total": 25, "cupo_disponible": 25, "horario": "Vie 12:00 - 15:00", "sede": "Salón de Música 1"},
    {"nombre": "Tango", "cupo_total": 25, "cupo_disponible": 25, "horario": "Lun y Mié 17:00 - 19:00", "sede": "Salón de Danza 2"},
    {"nombre": "Teatro", "cupo_total": 30, "cupo_disponible": 30, "horario": "Mar y Jue 17:00 - 19:00", "sede": "Auditorio"},
    {"nombre": "Ajedrez", "cupo_total": 30, "cupo_disponible": 30, "horario": "Vie 13:00 - 16:00", "sede": "Biblioteca Piso 1"},
]


def asegurar_catalogo_talleres():
    """Inicializa el catálogo oficial de talleres en INSCRIPTIONS_DB.talleres si está vacío."""
    if talleres_col.count_documents({}) == 0:
        for taller in CATALOGO_TALLERES_INICIAL:
            inscritos_actuales = registros_col.count_documents(
                {"taller": taller["nombre"], "estado": "activo"}
            )
            doc = dict(taller)
            doc["cupo_disponible"] = max(0, doc["cupo_total"] - inscritos_actuales)
            doc["creado_en"] = datetime.utcnow()
            talleres_col.insert_one(doc)
