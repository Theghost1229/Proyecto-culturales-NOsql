"""
Script de inicialización única para MongoDB Atlas:
1. Crea la colección USERS_DB.admins e inserta un administrador por defecto si no existe.
2. Inicializa el catálogo oficial de los 13 talleres en INSCRIPTIONS_DB.talleres.
3. Sincroniza cupos con Redis si está activo.
"""
from datetime import datetime
from werkzeug.security import generate_password_hash
from db import admins_col, asegurar_catalogo_talleres, talleres_col
from services.cache import sincronizar_todos_los_cupos, redis_esta_activo


def main():
    print("Conectando a MongoDB Atlas...")

    # 1. Crear colección admins en USERS_DB con un usuario administrador inicial
    if not admins_col.find_one({"_id": "ADMIN-001"}):
        admins_col.insert_one(
            {
                "_id": "ADMIN-001",
                "nombre": "Administrador General",
                "password": generate_password_hash("admin123"),
                "rol": "admin",
                "creado_en": datetime.utcnow(),
            }
        )
        print("[OK] Colección USERS_DB.admins creada con usuario inicial -> ID: ADMIN-001 | Pass: admin123")
    else:
        print("[INFO] El administrador ADMIN-001 ya existe en USERS_DB.admins.")

    # 2. Inicializar talleres
    asegurar_catalogo_talleres()
    total_talleres = talleres_col.count_documents({})
    print(f"[OK] Catálogo listo en INSCRIPTIONS_DB.talleres ({total_talleres} talleres).")

    # 3. Redis opcional
    if redis_esta_activo():
        sincronizar_todos_los_cupos()
        print("[OK] Redis detectado y sincronizado con CACHE_CUPOS.")
    else:
        print("[INFO] Redis no detectado; la app operará en modo respaldo atómico con MongoDB Atlas.")

    print("\n¡Listo! Ahora ejecuta: python app.py")


if __name__ == "__main__":
    main()
