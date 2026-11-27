import json
import os
import queue
import threading
import time
import uuid
from datetime import datetime
from urllib.parse import urlparse

from dotenv import load_dotenv
from db import mensajes_col, talleres_col

load_dotenv()

REDIS_URL = os.getenv("REDIS_URL", "").strip()
_redis_client = None
_redis_activo = False
_redis_error = ""

# Suscriptores SSE locales que escuchan eventos reenviados desde el hilo Pub/Sub de Redis
_suscriptores_lock = threading.Lock()
_suscriptores = []  # lista de tuplas (canales_set, queue.Queue)
_listener_iniciado = False


def _conectar_redis():
    global _redis_client, _redis_activo, _redis_error
    if not REDIS_URL:
        _redis_activo = False
        _redis_error = "REDIS_URL no configurado en .env"
        return
    try:
        import redis
        cliente = redis.from_url(
            REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=4,
            socket_timeout=5,
            health_check_interval=30,
        )
        cliente.ping()
        _redis_client = cliente
        _redis_activo = True
        _redis_error = ""
        _iniciar_hilo_pubsub()
    except Exception as exc:
        _redis_client = None
        _redis_activo = False
        _redis_error = str(exc)


def _despachar_a_suscriptores(canal: str, payload: dict):
    """Entrega el mensaje en vivo a todas las pestañas web suscritas a ese canal."""
    with _suscriptores_lock:
        for canales_set, q in list(_suscriptores):
            if "*" in canales_set or canal in canales_set:
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    pass


def _loop_pubsub_redis():
    """
    Un único hilo en segundo plano suscrito con PSUBSCRIBE a 'pubsub:*'.
    Consume 1 sola conexión en Redis Cloud/local sin importar cuántos usuarios estén conectados.
    """
    import redis

    while True:
        if not REDIS_URL:
            time.sleep(5)
            continue
        pubsub = None
        sub_client = None
        try:
            sub_client = redis.from_url(
                REDIS_URL,
                decode_responses=True,
                socket_connect_timeout=5,
                health_check_interval=30,
            )
            pubsub = sub_client.pubsub(ignore_subscribe_messages=True)
            pubsub.psubscribe("pubsub:*")

            for raw_msg in pubsub.listen():
                if raw_msg.get("type") != "pmessage":
                    continue
                canal_completo = str(raw_msg.get("channel", ""))
                canal_logico = canal_completo.replace("pubsub:", "", 1)
                data_str = raw_msg.get("data", "")
                try:
                    payload = json.loads(data_str)
                except Exception:
                    payload = {"canal": canal_logico, "texto": str(data_str)}
                _despachar_a_suscriptores(canal_logico, payload)
        except Exception:
            time.sleep(3)
        finally:
            try:
                if pubsub:
                    pubsub.close()
                if sub_client:
                    sub_client.close()
            except Exception:
                pass


def _iniciar_hilo_pubsub():
    global _listener_iniciado
    if _listener_iniciado or not _redis_activo:
        return
    _listener_iniciado = True
    hilo = threading.Thread(target=_loop_pubsub_redis, daemon=True)
    hilo.start()


# Intentar conexión al cargar el módulo
_conectar_redis()


def redis_esta_activo() -> bool:
    if not _redis_activo or _redis_client is None:
        return False
    try:
        _redis_client.ping()
        return True
    except Exception:
        return False


def normalizar_canal_taller(nombre_taller: str) -> str:
    return f"taller:{nombre_taller.strip()}"


# ==========================================
# 1. CACHÉ ATÓMICA DE CUPOS (CACHE_CUPOS)
# ==========================================
def sincronizar_cupo_redis(nombre_taller: str, cupo_disponible: int):
    if redis_esta_activo():
        try:
            _redis_client.set(f"cupo:{nombre_taller}", int(cupo_disponible))
        except Exception:
            pass


def sincronizar_todos_los_cupos():
    if not redis_esta_activo():
        return
    for t in talleres_col.find({}):
        sincronizar_cupo_redis(t["nombre"], t.get("cupo_disponible", 0))


def reservar_cupo_atomico(nombre_taller: str) -> bool:
    """
    Reserva 1 cupo de manera atómica usando DECR en Redis (single-threaded)
    y sincroniza en MongoDB Atlas. Si Redis no está activo, usa respaldo atómico en Atlas.
    """
    if redis_esta_activo():
        key = f"cupo:{nombre_taller}"
        try:
            if not _redis_client.exists(key):
                taller = talleres_col.find_one({"nombre": nombre_taller})
                if not taller:
                    return False
                _redis_client.set(key, int(taller.get("cupo_disponible", 0)))

            restante = _redis_client.decr(key)
            if restante < 0:
                _redis_client.incr(key)
                return False

            talleres_col.update_one(
                {"nombre": nombre_taller},
                {"$set": {"cupo_disponible": restante}},
            )
            return True
        except Exception:
            pass

    actualizado = talleres_col.find_one_and_update(
        {"nombre": nombre_taller, "cupo_disponible": {"$gt": 0}},
        {"$inc": {"cupo_disponible": -1}},
    )
    return actualizado is not None


def liberar_cupo_atomico(nombre_taller: str):
    taller = talleres_col.find_one_and_update(
        {"nombre": nombre_taller},
        {"$inc": {"cupo_disponible": 1}},
        return_document=True,
    )
    if taller and redis_esta_activo():
        sincronizar_cupo_redis(nombre_taller, taller.get("cupo_disponible", 0))


# ==========================================
# 2. CACHÉ DE TOKENS QR CON EXPIRE / TTL
# ==========================================
def guardar_token_qr_cache(token: str, taller: str, ttl_segundos: int):
    if redis_esta_activo():
        try:
            _redis_client.setex(f"qr:{token}", int(ttl_segundos), taller)
        except Exception:
            pass


def invalidar_token_qr_cache(token: str):
    if redis_esta_activo():
        try:
            _redis_client.delete(f"qr:{token}")
        except Exception:
            pass


# ==========================================
# 3. SERVICIO DE MENSAJERÍA (REDIS PUB/SUB + LISTAS)
# ==========================================
def publicar_mensaje(
    canal: str,
    remitente_id: str,
    remitente_nombre: str,
    rol: str,
    texto: str,
    tipo: str = "mensaje",
) -> dict:
    """
    Servicio de mensajería sobre Redis:
    1. Guarda el mensaje en una Lista de Redis (LPUSH + LTRIM) para historial ultrarrápido.
    2. Publica en tiempo real mediante PUBLISH pubsub:<canal> para todos los suscriptores.
    3. Guarda respaldo en INSCRIPTIONS_DB.mensajes para persistencia histórica.
    """
    ahora = datetime.now()
    payload = {
        "id": uuid.uuid4().hex[:10],
        "canal": canal,
        "remitente_id": str(remitente_id),
        "remitente_nombre": str(remitente_nombre),
        "rol": str(rol),
        "texto": str(texto).strip(),
        "tipo": tipo,  # 'mensaje', 'aviso', 'sistema'
        "fecha": ahora.strftime("%Y-%m-%d"),
        "hora": ahora.strftime("%H:%M:%S"),
        "motor": "Redis Pub/Sub" if redis_esta_activo() else "Respaldo Atlas",
    }

    # Respaldo persistente en Atlas
    try:
        doc_mongo = dict(payload)
        doc_mongo["timestamp"] = datetime.utcnow()
        mensajes_col.insert_one(doc_mongo)
    except Exception:
        pass

    if redis_esta_activo():
        try:
            json_msg = json.dumps(payload, ensure_ascii=False)
            lista_key = f"mensajeria:{canal}"
            _redis_client.lpush(lista_key, json_msg)
            _redis_client.ltrim(lista_key, 0, 49)  # conserva los últimos 50 mensajes en RAM
            _redis_client.publish(f"pubsub:{canal}", json_msg)
            return payload
        except Exception:
            pass

    # Si Redis no está conectado aún, igual despachamos localmente para no romper la UI
    _despachar_a_suscriptores(canal, payload)
    return payload


def obtener_historial_mensajes(canal: str, limite: int = 30) -> list:
    """
    Recupera los últimos mensajes del canal usando LRANGE sobre la Lista de Redis.
    Si la lista aún no está en caché, la hidrata desde MongoDB Atlas.
    """
    if redis_esta_activo():
        lista_key = f"mensajeria:{canal}"
        try:
            crudos = _redis_client.lrange(lista_key, 0, limite - 1)
            if crudos:
                mensajes = [json.loads(item) for item in crudos]
                mensajes.reverse()  # orden cronológico (más viejo arriba, nuevo abajo)
                return mensajes
        except Exception:
            pass

    # Respaldo / hidratación inicial desde Atlas
    docs = list(mensajes_col.find({"canal": canal}).sort("timestamp", -1).limit(limite))
    resultado = []
    for d in reversed(docs):
        resultado.append(
            {
                "id": d.get("id", ""),
                "canal": d.get("canal", canal),
                "remitente_id": d.get("remitente_id", ""),
                "remitente_nombre": d.get("remitente_nombre", ""),
                "rol": d.get("rol", ""),
                "texto": d.get("texto", ""),
                "tipo": d.get("tipo", "mensaje"),
                "fecha": d.get("fecha", ""),
                "hora": d.get("hora", ""),
                "motor": d.get("motor", "Atlas"),
            }
        )

    # Hidratar Redis para futuras lecturas en RAM
    if resultado and redis_esta_activo():
        try:
            lista_key = f"mensajeria:{canal}"
            pipe = _redis_client.pipeline()
            for msg in resultado:
                pipe.lpush(lista_key, json.dumps(msg, ensure_ascii=False))
            pipe.ltrim(lista_key, 0, 49)
            pipe.execute()
        except Exception:
            pass

    return resultado


def suscribirse_sse(canales: list):
    """Generador SSE conectado a los eventos publicados en Redis Pub/Sub."""
    q = queue.Queue(maxsize=50)
    canales_set = set(canales)
    entrada = (canales_set, q)
    with _suscriptores_lock:
        _suscriptores.append(entrada)

    try:
        # Evento inicial de confirmación de conexión
        yield f"data: {json.dumps({'tipo': 'conectado', 'redis': redis_esta_activo()})}\n\n"
        while True:
            try:
                msg = q.get(timeout=15)
                yield f"data: {json.dumps(msg, ensure_ascii=False)}\n\n"
            except queue.Empty:
                yield ": keepalive\n\n"
    finally:
        with _suscriptores_lock:
            if entrada in _suscriptores:
                _suscriptores.remove(entrada)


# ==========================================
# 4. MONITOR EN VIVO DE REDIS (PANEL ADMIN)
# ==========================================
def obtener_estado_redis() -> dict:
    host_seguro = "-"
    if REDIS_URL:
        try:
            parsed = urlparse(REDIS_URL)
            host_seguro = f"{parsed.hostname}:{parsed.port or 6379}"
        except Exception:
            host_seguro = "Configurado"

    if not redis_esta_activo():
        return {
            "activo": False,
            "host": host_seguro,
            "error": _redis_error or "Sin conexión a servidor Redis",
            "total_claves": 0,
            "cupos": [],
            "qrs": [],
            "canales_mensajes": [],
        }

    try:
        cupos = []
        for k in sorted(_redis_client.keys("cupo:*")):
            cupos.append({"clave": k, "valor": _redis_client.get(k)})

        qrs = []
        for k in sorted(_redis_client.keys("qr:*")):
            qrs.append(
                {
                    "clave": k,
                    "taller": _redis_client.get(k),
                    "ttl": _redis_client.ttl(k),
                }
            )

        canales_mensajes = []
        for k in sorted(_redis_client.keys("mensajeria:*")):
            canales_mensajes.append(
                {
                    "clave": k,
                    "cantidad": _redis_client.llen(k),
                }
            )

        return {
            "activo": True,
            "host": host_seguro,
            "error": "",
            "total_claves": _redis_client.dbsize(),
            "cupos": cupos,
            "qrs": qrs,
            "canales_mensajes": canales_mensajes,
        }
    except Exception as exc:
        return {
            "activo": False,
            "host": host_seguro,
            "error": str(exc),
            "total_claves": 0,
            "cupos": [],
            "qrs": [],
            "canales_mensajes": [],
        }
