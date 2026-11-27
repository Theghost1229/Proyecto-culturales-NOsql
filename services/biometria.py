import math
from datetime import datetime
from db import patrones_col

LONGITUD_VECTOR = 128
UMBRAL_DISTANCIA_EUCLIDIANA = 0.56  # Estándar de face-api.js (menor distancia = mayor parecido)


def _validar_vector(vector) -> list:
    if not isinstance(vector, list) or len(vector) != LONGITUD_VECTOR:
        raise ValueError(
            f"Vector facial inválido. Se esperaban {LONGITUD_VECTOR} valores numéricos de face-api.js."
        )
    try:
        return [round(float(x), 6) for x in vector]
    except (TypeError, ValueError):
        raise ValueError("El vector facial contiene datos no numéricos.")


def _distancia_euclidiana(v1: list, v2: list) -> float:
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(v1, v2)))


def _similitud_porcentaje(v1: list, v2: list, distancia: float) -> float:
    """Calcula similitud coseno en porcentaje (intuitiva para mostrar en pantalla)."""
    dot = sum(a * b for a, b in zip(v1, v2))
    norm1 = math.sqrt(sum(a * a for a in v1))
    norm2 = math.sqrt(sum(b * b for b in v2))
    if norm1 > 0 and norm2 > 0:
        cos_sim = max(0.0, min(1.0, dot / (norm1 * norm2)))
        return round(cos_sim * 100.0, 2)
    return round(max(0.0, (1.0 - distancia) * 100.0), 2)


def enrolar_rostro_vector(id_alumno: str, vector_facial: list) -> dict:
    """
    Guarda únicamente el vector matemático de 128 números (~1.5 KB) en BIOMETRICS_DB.patrones.
    No almacena fotografías para proteger la privacidad y ahorrar espacio en MongoDB Atlas.
    """
    try:
        vector_limpio = _validar_vector(vector_facial)

        patrones_col.update_one(
            {"id_alumno": str(id_alumno)},
            {
                "$set": {
                    "id_alumno": str(id_alumno),
                    "vector_facial": vector_limpio,
                    "proveedor_api": "face-api.js",
                    "estado_biometrico": "enrolado",
                    "fecha_registro": datetime.utcnow(),
                }
            },
            upsert=True,
        )

        return {
            "ok": True,
            "mensaje": "Rostro registrado con éxito en MongoDB Atlas (vector biométrico de 128 puntos, ~1.5 KB).",
        }
    except ValueError as err:
        return {"ok": False, "mensaje": str(err)}
    except Exception as err:
        return {"ok": False, "mensaje": f"Error al guardar patrón biométrico: {str(err)}"}


def verificar_rostro_vector(vector_facial: list, id_alumno_esperado: str = None, umbral: float = UMBRAL_DISTANCIA_EUCLIDIANA) -> dict:
    """
    Compara el vector facial capturado en el navegador contra los vectores guardados
    en BIOMETRICS_DB.patrones usando distancia euclidiana.
    """
    try:
        vector_consulta = _validar_vector(vector_facial)

        patrones = list(
            patrones_col.find(
                {
                    "estado_biometrico": "enrolado",
                    "vector_facial": {"$exists": True, "$type": "array"},
                }
            )
        )

        if not patrones:
            return {
                "ok": False,
                "mensaje": "No hay rostros enrolados con face-api.js todavía. Registra tu rostro primero desde el panel del alumno.",
            }

        mejor_patron = None
        mejor_distancia = float("inf")

        for p in patrones:
            vec_guardado = p.get("vector_facial")
            if not isinstance(vec_guardado, list) or len(vec_guardado) != LONGITUD_VECTOR:
                continue
            dist = _distancia_euclidiana(vector_consulta, vec_guardado)
            if dist < mejor_distancia:
                mejor_distancia = dist
                mejor_patron = p

        if not mejor_patron or mejor_distancia > umbral:
            return {
                "ok": False,
                "mensaje": (
                    f"No se encontró coincidencia facial (distancia {round(mejor_distancia, 3)} mayor al límite {umbral}). "
                    "Asegúrate de tener buena iluminación y haber registrado tu rostro antes."
                ),
            }

        id_detectado = str(mejor_patron["id_alumno"])
        similitud = _similitud_porcentaje(vector_consulta, mejor_patron["vector_facial"], mejor_distancia)

        if id_alumno_esperado and str(id_alumno_esperado).strip() != id_detectado:
            return {
                "ok": False,
                "mensaje": (
                    f"Suplantación bloqueada: el rostro detectado corresponde a la boleta {id_detectado}, "
                    f"no a {id_alumno_esperado}."
                ),
            }

        return {
            "ok": True,
            "id_alumno": id_detectado,
            "similitud": similitud,
            "distancia": round(mejor_distancia, 4),
            "mensaje": f"Identidad verificada con face-api.js ({similitud}% de similitud).",
        }

    except ValueError as err:
        return {"ok": False, "mensaje": str(err)}
    except Exception as err:
        return {"ok": False, "mensaje": f"Error al verificar rostro: {str(err)}"}
