import base64
import csv
import io
import json
import os
import secrets
from datetime import datetime, timedelta
from functools import wraps

import qrcode
from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    stream_with_context,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from db import (
    admins_col,
    alumnos_col,
    asistencias_col,
    asegurar_catalogo_talleres,
    patrones_col,
    profesores_col,
    registros_col,
    sesiones_qr_col,
    talleres_col,
)
from services.biometria import enrolar_rostro_vector, verificar_rostro_vector
from services.cache import (
    guardar_token_qr_cache,
    invalidar_token_qr_cache,
    liberar_cupo_atomico,
    normalizar_canal_taller,
    obtener_estado_redis,
    obtener_historial_mensajes,
    publicar_mensaje,
    redis_esta_activo,
    reservar_cupo_atomico,
    sincronizar_cupo_redis,
    sincronizar_todos_los_cupos,
    suscribirse_sse,
)

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "upiicsa_talleres_dev_secret_2026")
BASE_URL = os.getenv("BASE_URL", "").strip().rstrip("/")

# Inicializa el catálogo de talleres y sincroniza cupos en Redis
try:
    asegurar_catalogo_talleres()
    sincronizar_todos_los_cupos()
except Exception as e:
    print(f"[ADVERTENCIA] No se pudo inicializar el catálogo al arranque: {e}")


# ==========================================
# HELPERS DE AUTENTICACIÓN Y SEGURIDAD
# ==========================================
def verificar_password(password_guardada: str, password_ingresada: str) -> bool:
    if not password_guardada:
        return False
    if password_guardada.startswith(("scrypt:", "pbkdf2:")):
        return check_password_hash(password_guardada, password_ingresada)
    return password_guardada == password_ingresada


def login_requerido(rol_esperado=None):
    def decorador(f):
        @wraps(f)
        def envuelto(*args, **kwargs):
            if "user_id" not in session:
                flash("Inicia sesión para continuar.", "warning")
                return redirect(url_for("login"))
            if rol_esperado and session.get("rol") != rol_esperado:
                flash("No tienes permiso para acceder a esta vista.", "danger")
                return redirect(url_for("inicio"))
            return f(*args, **kwargs)
        return envuelto
    return decorador


def generar_qr_base64(contenido: str) -> str:
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=3,
    )
    qr.add_data(contenido)
    qr.make(fit=True)
    img = qr.make_image(fill_color="#1f1421", back_color="white")
    buffer = io.BytesIO()
    img.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("utf-8")


def tiene_biometria_activa(patron: dict) -> bool:
    return bool(
        patron
        and patron.get("estado_biometrico") == "enrolado"
        and isinstance(patron.get("vector_facial"), list)
        and len(patron.get("vector_facial")) == 128
    )


def obtener_talleres_de_alumno(id_alumno: str, alumno_doc: dict = None) -> list:
    if alumno_doc is None:
        alumno_doc = alumnos_col.find_one({"_id": str(id_alumno)})

    mis_talleres = set()
    if alumno_doc:
        activos = alumno_doc.get("talleres_activos", [])
        if isinstance(activos, list):
            mis_talleres.update(str(t) for t in activos if t)
        elif isinstance(activos, str):
            mis_talleres.add(activos)

    for reg in registros_col.find({"id_alumno": str(id_alumno), "estado": "activo"}):
        taller_val = reg.get("taller")
        if isinstance(taller_val, list):
            mis_talleres.update(str(t) for t in taller_val if t)
        elif isinstance(taller_val, str):
            mis_talleres.add(taller_val)

    return sorted(mis_talleres)


def obtener_alumnos_de_taller(nombre_taller: str) -> list:
    ids_inscritos = set()
    fechas_inscripcion = {}

    for reg in registros_col.find({"taller": nombre_taller, "estado": "activo"}):
        id_al = str(reg.get("id_alumno", ""))
        if id_al:
            ids_inscritos.add(id_al)
            fechas_inscripcion[id_al] = reg.get("fecha_inscripcion", "-")

    for al in alumnos_col.find({"talleres_activos": nombre_taller}):
        ids_inscritos.add(str(al["_id"]))

    resultado = []
    for id_al in sorted(ids_inscritos):
        al = alumnos_col.find_one({"_id": id_al})
        patron = patrones_col.find_one({"id_alumno": id_al})
        resultado.append(
            {
                "id_alumno": id_al,
                "nombre": f"{al.get('nombre', '')} {al.get('apellido', '')}".strip() if al else "Alumno sin perfil",
                "carrera": al.get("carrera", "-") if al else "-",
                "fecha_inscripcion": fechas_inscripcion.get(id_al, "-"),
                "biometria": tiene_biometria_activa(patron),
            }
        )
    return resultado


def alumno_inscrito_en_taller(id_alumno: str, nombre_taller: str) -> bool:
    return nombre_taller in obtener_talleres_de_alumno(id_alumno)


def canales_permitidos_usuario() -> list:
    rol = session.get("rol")
    user_id = session.get("user_id")
    if rol == "admin":
        talleres = [normalizar_canal_taller(t["nombre"]) for t in talleres_col.find({}).sort("nombre", 1)]
        return ["global"] + talleres
    if rol == "profesor":
        prof = profesores_col.find_one({"_id": user_id})
        taller = prof.get("taller_asignado", "") if prof else ""
        canales = ["global"]
        if taller:
            canales.append(normalizar_canal_taller(taller))
        return canales
    if rol == "alumno":
        mis = obtener_talleres_de_alumno(user_id)
        return ["global"] + [normalizar_canal_taller(t) for t in mis]
    return []


# ==========================================
# RUTAS GENERALES: INICIO, LOGIN Y REGISTRO
# ==========================================
@app.route("/")
def inicio():
    rol = session.get("rol")
    if rol == "alumno":
        return redirect(url_for("alumno_dashboard"))
    if rol == "profesor":
        return redirect(url_for("profesor_dashboard"))
    if rol == "admin":
        return redirect(url_for("admin_dashboard"))
    return redirect(url_for("login"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        rol = request.form.get("rol", "alumno")
        user_id = request.form.get("user_id", "").strip()
        password = request.form.get("password", "").strip()

        if not user_id or not password:
            flash("Ingresa tu identificador y contraseña.", "danger")
            return redirect(url_for("login"))

        if rol == "alumno":
            usuario = alumnos_col.find_one({"_id": user_id})
            if not usuario:
                flash("Boleta no encontrada en USERS_DB.alumnos.", "danger")
                return redirect(url_for("login"))
            if "password" not in usuario:
                flash(
                    "Esta boleta fue registrada sin contraseña en Atlas. "
                    "Crea tu contraseña desde 'Registrarse' usando la misma boleta.",
                    "warning",
                )
                return redirect(url_for("registro"))
            if not verificar_password(usuario.get("password", ""), password):
                flash("Contraseña incorrecta.", "danger")
                return redirect(url_for("login"))
            session["user_id"] = str(usuario["_id"])
            session["nombre"] = f"{usuario.get('nombre', '')} {usuario.get('apellido', '')}".strip()
            session["rol"] = "alumno"
            return redirect(url_for("alumno_dashboard"))

        elif rol == "profesor":
            usuario = profesores_col.find_one({"_id": user_id})
            if not usuario or not verificar_password(usuario.get("password", ""), password):
                flash("Credenciales de profesor inválidas en USERS_DB.profesores.", "danger")
                return redirect(url_for("login"))
            session["user_id"] = str(usuario["_id"])
            session["nombre"] = usuario.get("nombre", "Profesor")
            session["taller_asignado"] = usuario.get("taller_asignado", "")
            session["rol"] = "profesor"
            return redirect(url_for("profesor_dashboard"))

        elif rol == "admin":
            usuario = admins_col.find_one({"_id": user_id})
            if not usuario or not verificar_password(usuario.get("password", ""), password):
                flash("Credenciales de administrador inválidas en USERS_DB.admins.", "danger")
                return redirect(url_for("login"))
            session["user_id"] = str(usuario["_id"])
            session["nombre"] = usuario.get("nombre", "Administrador")
            session["rol"] = "admin"
            return redirect(url_for("admin_dashboard"))

    return render_template("login.html")


@app.route("/registro", methods=["GET", "POST"])
def registro():
    if request.method == "POST":
        boleta = request.form.get("boleta", "").strip()
        nombre = request.form.get("nombre", "").strip()
        apellido = request.form.get("apellido", "").strip()
        carrera = request.form.get("carrera", "").strip()
        password = request.form.get("password", "").strip()
        vector_json = request.form.get("vector_facial", "").strip()

        if not all([boleta, nombre, apellido, carrera, password]):
            flash("Completa todos los campos obligatorios.", "danger")
            return redirect(url_for("registro"))

        existente = alumnos_col.find_one({"_id": boleta})
        if existente and existente.get("password"):
            flash("Esa boleta ya está registrada. Inicia sesión.", "warning")
            return redirect(url_for("login"))

        if existente and not existente.get("password"):
            alumnos_col.update_one(
                {"_id": boleta},
                {
                    "$set": {
                        "nombre": nombre,
                        "apellido": apellido,
                        "carrera": carrera,
                        "password": generate_password_hash(password),
                    }
                },
            )
        else:
            alumnos_col.insert_one(
                {
                    "_id": boleta,
                    "nombre": nombre,
                    "apellido": apellido,
                    "carrera": carrera,
                    "password": generate_password_hash(password),
                    "talleres_activos": [],
                }
            )

        if vector_json:
            try:
                vector = json.loads(vector_json)
                res_bio = enrolar_rostro_vector(boleta, vector)
                if res_bio["ok"]:
                    flash("Cuenta creada y vector facial guardado en MongoDB Atlas.", "success")
                else:
                    flash(f"Cuenta creada, pero el enrolamiento facial quedó pendiente: {res_bio['mensaje']}", "warning")
            except Exception:
                flash("Cuenta creada. Puedes registrar tu rostro desde tu panel de alumno.", "warning")
        else:
            flash("Cuenta creada correctamente. Ya puedes iniciar sesión y registrar tu rostro.", "success")

        return redirect(url_for("login"))

    return render_template("registro.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("Sesión cerrada correctamente.", "info")
    return redirect(url_for("login"))


# ==========================================
# API DE MENSAJERÍA EN TIEMPO REAL (REDIS PUB/SUB + LISTAS)
# ==========================================
@app.route("/api/mensajes/historial")
@login_requerido()
def api_mensajes_historial():
    canal = request.args.get("canal", "global").strip()
    permitidos = canales_permitidos_usuario()
    if canal not in permitidos:
        return jsonify({"ok": False, "mensaje": "No tienes acceso a este canal."}), 403
    mensajes = obtener_historial_mensajes(canal, limite=40)
    return jsonify({"ok": True, "canal": canal, "mensajes": mensajes, "redis_activo": redis_esta_activo()})


@app.route("/api/mensajes/enviar", methods=["POST"])
@login_requerido()
def api_mensajes_enviar():
    data = request.get_json(silent=True) or {}
    canal = data.get("canal", "").strip()
    texto = data.get("texto", "").strip()

    if not texto:
        return jsonify({"ok": False, "mensaje": "Escribe un mensaje antes de enviar."}), 400
    if len(texto) > 500:
        return jsonify({"ok": False, "mensaje": "El mensaje no puede superar los 500 caracteres."}), 400

    rol = session.get("rol")
    permitidos = canales_permitidos_usuario()
    if canal not in permitidos:
        return jsonify({"ok": False, "mensaje": "No tienes permiso para escribir en este canal."}), 403
    if canal == "global" and rol != "admin":
        return jsonify({"ok": False, "mensaje": "Solo el Administrador puede publicar avisos globales."}), 403

    tipo = "aviso" if rol in ("admin", "profesor") else "mensaje"
    payload = publicar_mensaje(
        canal=canal,
        remitente_id=session["user_id"],
        remitente_nombre=session.get("nombre", session["user_id"]),
        rol=rol,
        texto=texto,
        tipo=tipo,
    )
    return jsonify({"ok": True, "mensaje": payload}), 200


@app.route("/api/mensajes/stream")
@login_requerido()
def api_mensajes_stream():
    permitidos = canales_permitidos_usuario()
    if session.get("rol") == "admin":
        canales = ["*"]
    else:
        canales = permitidos

    return Response(
        stream_with_context(suscribirse_sse(canales)),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


# ==========================================
# VISTA DEL ALUMNO
# ==========================================
@app.route("/alumno")
@login_requerido("alumno")
def alumno_dashboard():
    id_alumno = session["user_id"]
    alumno = alumnos_col.find_one({"_id": id_alumno})
    patron = patrones_col.find_one({"id_alumno": id_alumno})
    biometria_lista = tiene_biometria_activa(patron)
    talleres = list(talleres_col.find({}).sort("nombre", 1))
    mis_talleres = obtener_talleres_de_alumno(id_alumno, alumno)

    historial_asistencias = list(
        asistencias_col.find({"id_alumno": id_alumno}).sort("timestamp", -1).limit(30)
    )

    return render_template(
        "alumno_dashboard.html",
        alumno=alumno,
        patron=patron,
        biometria_lista=biometria_lista,
        talleres=talleres,
        mis_talleres=mis_talleres,
        asistencias=historial_asistencias,
        redis_activo=redis_esta_activo(),
    )


@app.route("/alumno/inscribir", methods=["POST"])
@login_requerido("alumno")
def alumno_inscribir():
    id_alumno = session["user_id"]
    nombre_taller = request.form.get("taller", "").strip()

    if not nombre_taller:
        flash("Selecciona un taller válido.", "danger")
        return redirect(url_for("alumno_dashboard"))

    if alumno_inscrito_en_taller(id_alumno, nombre_taller):
        flash(f"Ya estás inscrito en {nombre_taller}.", "warning")
        return redirect(url_for("alumno_dashboard"))

    if not reservar_cupo_atomico(nombre_taller):
        flash(f"Lo sentimos, ya no hay cupo disponible en {nombre_taller}.", "danger")
        return redirect(url_for("alumno_dashboard"))

    registros_col.insert_one(
        {
            "id_alumno": id_alumno,
            "taller": nombre_taller,
            "fecha_inscripcion": datetime.now().strftime("%d/%m/%Y"),
            "estado": "activo",
        }
    )
    alumnos_col.update_one(
        {"_id": id_alumno},
        {"$addToSet": {"talleres_activos": nombre_taller}},
    )

    # Notificación automática en tiempo real vía Redis Pub/Sub
    publicar_mensaje(
        canal=normalizar_canal_taller(nombre_taller),
        remitente_id="SISTEMA",
        remitente_nombre="Sistema de Inscripciones",
        rol="sistema",
        texto=f"Nuevo alumno inscrito: {session.get('nombre')} ({id_alumno}).",
        tipo="sistema",
    )

    flash(f"¡Inscripción exitosa en {nombre_taller}!", "success")
    return redirect(url_for("alumno_dashboard"))


@app.route("/alumno/baja", methods=["POST"])
@login_requerido("alumno")
def alumno_baja():
    id_alumno = session["user_id"]
    nombre_taller = request.form.get("taller", "").strip()

    registros_col.update_many(
        {"id_alumno": id_alumno, "taller": nombre_taller, "estado": "activo"},
        {"$set": {"estado": "baja"}},
    )
    alumnos_col.update_one(
        {"_id": id_alumno},
        {"$pull": {"talleres_activos": nombre_taller}},
    )
    liberar_cupo_atomico(nombre_taller)

    publicar_mensaje(
        canal=normalizar_canal_taller(nombre_taller),
        remitente_id="SISTEMA",
        remitente_nombre="Sistema de Inscripciones",
        rol="sistema",
        texto=f"Baja registrada: {session.get('nombre')} ({id_alumno}) liberó 1 cupo.",
        tipo="sistema",
    )

    flash(f"Te diste de baja de {nombre_taller}.", "info")
    return redirect(url_for("alumno_dashboard"))


@app.route("/api/biometria/enrolar", methods=["POST"])
@login_requerido("alumno")
def api_enrolar_biometria():
    data = request.get_json(silent=True) or {}
    vector = data.get("vector")
    resultado = enrolar_rostro_vector(session["user_id"], vector)
    status = 200 if resultado["ok"] else 400
    return jsonify(resultado), status


# ==========================================
# VISTA DEL PROFESOR Y GENERACIÓN DE QR
# ==========================================
@app.route("/profesor")
@login_requerido("profesor")
def profesor_dashboard():
    profesor = profesores_col.find_one({"_id": session["user_id"]})
    taller = profesor.get("taller_asignado", "") if profesor else session.get("taller_asignado", "")

    alumnos_inscritos = obtener_alumnos_de_taller(taller)
    hoy = datetime.now().strftime("%Y-%m-%d")

    ahora = datetime.utcnow()
    sesion_qr = sesiones_qr_col.find_one(
        {
            "id_profesor": session["user_id"],
            "taller": taller,
            "activa": True,
            "expira_en": {"$gt": ahora},
        },
        sort=[("creado_en", -1)],
    )

    qr_img_b64 = None
    qr_url = None
    if sesion_qr:
        base = BASE_URL if BASE_URL else request.host_url.rstrip("/")
        qr_url = f"{base}{url_for('vista_pase_lista', token=sesion_qr['token'])}"
        qr_img_b64 = generar_qr_base64(qr_url)

    asistencias_hoy = list(
        asistencias_col.find({"taller": taller, "fecha": hoy}).sort("timestamp", -1)
    )

    return render_template(
        "profesor_dashboard.html",
        profesor=profesor,
        taller=taller,
        canal_taller=normalizar_canal_taller(taller),
        alumnos=alumnos_inscritos,
        sesion_qr=sesion_qr,
        qr_img_b64=qr_img_b64,
        qr_url=qr_url,
        asistencias_hoy=asistencias_hoy,
        hoy=hoy,
        redis_activo=redis_esta_activo(),
    )


@app.route("/profesor/generar-qr", methods=["POST"])
@login_requerido("profesor")
def profesor_generar_qr():
    profesor = profesores_col.find_one({"_id": session["user_id"]})
    taller = profesor.get("taller_asignado", "")
    minutos = int(request.form.get("minutos", 30))
    minutos = max(5, min(180, minutos))

    sesiones_qr_col.update_many(
        {"id_profesor": session["user_id"], "taller": taller, "activa": True},
        {"$set": {"activa": False}},
    )

    token = secrets.token_urlsafe(16)
    ahora = datetime.utcnow()
    expira = ahora + timedelta(minutes=minutos)

    sesiones_qr_col.insert_one(
        {
            "token": token,
            "taller": taller,
            "id_profesor": session["user_id"],
            "profesor_nombre": profesor.get("nombre", ""),
            "fecha": datetime.now().strftime("%Y-%m-%d"),
            "creado_en": ahora,
            "expira_en": expira,
            "activa": True,
        }
    )
    guardar_token_qr_cache(token, taller, minutos * 60)

    # Notificar en tiempo real a los alumnos del taller que el pase de lista abrió
    publicar_mensaje(
        canal=normalizar_canal_taller(taller),
        remitente_id=session["user_id"],
        remitente_nombre=profesor.get("nombre", "Profesor"),
        rol="sistema",
        texto=f"Pase de lista QR abierto para {taller} (vigencia: {minutos} min).",
        tipo="sistema",
    )

    flash(f"Código QR generado para {taller} (válido por {minutos} minutos).", "success")
    return redirect(url_for("profesor_dashboard"))


@app.route("/profesor/cerrar-qr/<token>", methods=["POST"])
@login_requerido("profesor")
def profesor_cerrar_qr(token):
    profesor = profesores_col.find_one({"_id": session["user_id"]})
    taller = profesor.get("taller_asignado", "") if profesor else ""
    sesiones_qr_col.update_one(
        {"token": token, "id_profesor": session["user_id"]},
        {"$set": {"activa": False}},
    )
    invalidar_token_qr_cache(token)
    if taller:
        publicar_mensaje(
            canal=normalizar_canal_taller(taller),
            remitente_id="SISTEMA",
            remitente_nombre="Pase de Lista",
            rol="sistema",
            texto=f"El profesor cerró el código QR de {taller}.",
            tipo="sistema",
        )
    flash("Sesión de código QR cerrada.", "info")
    return redirect(url_for("profesor_dashboard"))


@app.route("/api/profesor/asistencias-hoy")
@login_requerido("profesor")
def api_profesor_asistencias_hoy():
    profesor = profesores_col.find_one({"_id": session["user_id"]})
    taller = profesor.get("taller_asignado", "")
    hoy = datetime.now().strftime("%Y-%m-%d")
    docs = list(asistencias_col.find({"taller": taller, "fecha": hoy}).sort("timestamp", -1))
    lista = [
        {
            "id_alumno": d.get("id_alumno"),
            "nombre_alumno": d.get("nombre_alumno"),
            "hora": d.get("hora"),
            "similitud": d.get("similitud_facial", d.get("similitud_aws", "-")),
            "estado": d.get("estado", "presente"),
        }
        for d in docs
    ]
    return jsonify({"asistencias": lista, "total": len(lista)})


# ==========================================
# FLUJO QR -> RECONOCIMIENTO FACIAL (PASE DE LISTA)
# ==========================================
@app.route("/pase-lista/<token>")
def vista_pase_lista(token):
    sesion_qr = sesiones_qr_col.find_one({"token": token})
    if not sesion_qr:
        return render_template("pase_lista.html", error="Código QR no válido o inexistente.", sesion_qr=None)

    if not sesion_qr.get("activa") or sesion_qr.get("expira_en", datetime.min) < datetime.utcnow():
        return render_template(
            "pase_lista.html",
            error="Este código QR ya expiró o fue cerrado por el profesor.",
            sesion_qr=sesion_qr,
        )

    boleta_actual = session.get("user_id") if session.get("rol") == "alumno" else ""
    return render_template(
        "pase_lista.html",
        error=None,
        sesion_qr=sesion_qr,
        boleta_actual=boleta_actual,
    )


@app.route("/api/biometria/pase-lista", methods=["POST"])
def api_biometria_pase_lista():
    data = request.get_json(silent=True) or {}
    token = data.get("token", "").strip()
    vector = data.get("vector")
    boleta_form = data.get("boleta", "").strip()

    sesion_qr = sesiones_qr_col.find_one({"token": token})
    if not sesion_qr or not sesion_qr.get("activa") or sesion_qr.get("expira_en", datetime.min) < datetime.utcnow():
        return jsonify({"ok": False, "mensaje": "El código QR no es válido o ya expiró."}), 400

    boleta_esperada = None
    if session.get("rol") == "alumno":
        boleta_esperada = session.get("user_id")
    elif boleta_form:
        boleta_esperada = boleta_form

    verificacion = verificar_rostro_vector(vector, id_alumno_esperado=boleta_esperada)
    if not verificacion["ok"]:
        return jsonify(verificacion), 401

    id_alumno = verificacion["id_alumno"]
    taller = sesion_qr["taller"]

    if not alumno_inscrito_en_taller(id_alumno, taller):
        return jsonify(
            {
                "ok": False,
                "mensaje": f"Rostro identificado ({id_alumno}), pero no estás inscrito en el taller '{taller}'.",
            }
        ), 403

    hoy = datetime.now().strftime("%Y-%m-%d")
    ya_registro = asistencias_col.find_one({"id_alumno": id_alumno, "taller": taller, "fecha": hoy})
    if ya_registro:
        return jsonify(
            {
                "ok": True,
                "duplicado": True,
                "mensaje": f"Tu asistencia en {taller} ya estaba registrada hoy a las {ya_registro.get('hora')}.",
                "similitud": verificacion["similitud"],
            }
        ), 200

    alumno = alumnos_col.find_one({"_id": id_alumno})
    nombre_completo = (
        f"{alumno.get('nombre', '')} {alumno.get('apellido', '')}".strip()
        if alumno
        else id_alumno
    )

    hora_actual = datetime.now().strftime("%H:%M:%S")
    asistencias_col.insert_one(
        {
            "id_alumno": id_alumno,
            "nombre_alumno": nombre_completo,
            "taller": taller,
            "id_profesor": sesion_qr.get("id_profesor"),
            "token_qr": token,
            "fecha": hoy,
            "hora": hora_actual,
            "timestamp": datetime.utcnow(),
            "similitud_facial": verificacion["similitud"],
            "distancia_euclidiana": verificacion["distancia"],
            "metodo": "QR + face-api.js",
            "estado": "presente",
        }
    )

    # Publicar evento en vivo vía Redis Pub/Sub al canal del taller
    publicar_mensaje(
        canal=normalizar_canal_taller(taller),
        remitente_id=id_alumno,
        remitente_nombre="Pase de Lista Biométrico",
        rol="sistema",
        texto=f"Asistencia confirmada: {nombre_completo} ({id_alumno}) - {verificacion['similitud']}% similitud.",
        tipo="sistema",
    )

    return jsonify(
        {
            "ok": True,
            "duplicado": False,
            "id_alumno": id_alumno,
            "nombre_alumno": nombre_completo,
            "taller": taller,
            "hora": hora_actual,
            "similitud": verificacion["similitud"],
            "mensaje": f"¡Asistencia registrada para {nombre_completo} ({verificacion['similitud']}% similitud)!",
        }
    ), 200


# ==========================================
# VISTA DEL ADMINISTRADOR
# ==========================================
@app.route("/admin")
@login_requerido("admin")
def admin_dashboard():
    talleres = list(talleres_col.find({}).sort("nombre", 1))
    profesores = list(profesores_col.find({}).sort("_id", 1))
    alumnos = list(alumnos_col.find({}).sort("_id", 1))
    admins = list(admins_col.find({}).sort("_id", 1))

    filtro_taller = request.args.get("taller", "").strip()
    filtro_fecha = request.args.get("fecha", "").strip()
    query_asist = {}
    if filtro_taller:
        query_asist["taller"] = filtro_taller
    if filtro_fecha:
        query_asist["fecha"] = filtro_fecha

    asistencias = list(asistencias_col.find(query_asist).sort("timestamp", -1).limit(100))

    patrones_ids = {
        p["id_alumno"]
        for p in patrones_col.find(
            {"estado_biometrico": "enrolado", "vector_facial": {"$exists": True}}
        )
    }
    hoy = datetime.now().strftime("%Y-%m-%d")
    estado_redis = obtener_estado_redis()

    stats = {
        "total_alumnos": len(alumnos),
        "total_profesores": len(profesores),
        "total_talleres": len(talleres),
        "total_biometria": len(patrones_ids),
        "asistencias_hoy": asistencias_col.count_documents({"fecha": hoy}),
        "redis_activo": estado_redis["activo"],
    }

    return render_template(
        "admin_dashboard.html",
        stats=stats,
        estado_redis=estado_redis,
        talleres=talleres,
        profesores=profesores,
        alumnos=alumnos,
        admins=admins,
        asistencias=asistencias,
        patrones_ids=patrones_ids,
        filtro_taller=filtro_taller,
        filtro_fecha=filtro_fecha,
    )


@app.route("/api/admin/redis-estado")
@login_requerido("admin")
def api_admin_redis_estado():
    return jsonify(obtener_estado_redis())


@app.route("/admin/taller/crear", methods=["POST"])
@login_requerido("admin")
def admin_crear_taller():
    nombre = request.form.get("nombre", "").strip()
    cupo_total = int(request.form.get("cupo_total", 30))
    horario = request.form.get("horario", "").strip()
    sede = request.form.get("sede", "").strip()

    if not nombre:
        flash("El nombre del taller es obligatorio.", "danger")
        return redirect(url_for("admin_dashboard"))

    if talleres_col.find_one({"nombre": nombre}):
        flash("Ya existe un taller con ese nombre.", "warning")
        return redirect(url_for("admin_dashboard"))

    talleres_col.insert_one(
        {
            "nombre": nombre,
            "cupo_total": cupo_total,
            "cupo_disponible": cupo_total,
            "horario": horario or "Por definir",
            "sede": sede or "UPIICSA",
            "creado_en": datetime.utcnow(),
        }
    )
    sincronizar_cupo_redis(nombre, cupo_total)
    flash(f"Taller '{nombre}' creado con {cupo_total} lugares.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/taller/cupo", methods=["POST"])
@login_requerido("admin")
def admin_actualizar_cupo():
    nombre = request.form.get("nombre", "").strip()
    nuevo_cupo = int(request.form.get("cupo_disponible", 0))
    talleres_col.update_one(
        {"nombre": nombre},
        {"$set": {"cupo_disponible": max(0, nuevo_cupo)}},
    )
    sincronizar_cupo_redis(nombre, max(0, nuevo_cupo))
    flash(f"Cupo disponible de '{nombre}' actualizado a {nuevo_cupo}.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/profesor/crear", methods=["POST"])
@login_requerido("admin")
def admin_crear_profesor():
    prof_id = request.form.get("prof_id", "").strip()
    nombre = request.form.get("nombre", "").strip()
    password = request.form.get("password", "").strip()
    taller_asignado = request.form.get("taller_asignado", "").strip()

    if not all([prof_id, nombre, password, taller_asignado]):
        flash("Todos los campos del profesor son obligatorios.", "danger")
        return redirect(url_for("admin_dashboard"))

    if profesores_col.find_one({"_id": prof_id}):
        flash("Ese ID de profesor ya existe.", "warning")
        return redirect(url_for("admin_dashboard"))

    profesores_col.insert_one(
        {
            "_id": prof_id,
            "nombre": nombre,
            "password": generate_password_hash(password),
            "taller_asignado": taller_asignado,
        }
    )
    flash(f"Profesor {nombre} ({prof_id}) asignado a {taller_asignado}.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/profesor/eliminar/<prof_id>", methods=["POST"])
@login_requerido("admin")
def admin_eliminar_profesor(prof_id):
    profesores_col.delete_one({"_id": prof_id})
    flash(f"Profesor {prof_id} eliminado.", "info")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/admin/crear", methods=["POST"])
@login_requerido("admin")
def admin_crear_admin():
    admin_id = request.form.get("admin_id", "").strip()
    nombre = request.form.get("nombre", "").strip()
    password = request.form.get("password", "").strip()

    if not all([admin_id, nombre, password]):
        flash("Completa todos los campos del administrador.", "danger")
        return redirect(url_for("admin_dashboard"))

    if admins_col.find_one({"_id": admin_id}):
        flash("Ese ID de administrador ya existe.", "warning")
        return redirect(url_for("admin_dashboard"))

    admins_col.insert_one(
        {
            "_id": admin_id,
            "nombre": nombre,
            "password": generate_password_hash(password),
            "rol": "admin",
            "creado_en": datetime.utcnow(),
        }
    )
    flash(f"Administrador {admin_id} creado en USERS_DB.admins.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/exportar-csv")
@login_requerido("admin")
def admin_exportar_csv():
    filtro_taller = request.args.get("taller", "").strip()
    filtro_fecha = request.args.get("fecha", "").strip()
    query = {}
    if filtro_taller:
        query["taller"] = filtro_taller
    if filtro_fecha:
        query["fecha"] = filtro_fecha

    docs = list(asistencias_col.find(query).sort("timestamp", -1))

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Fecha", "Hora", "Boleta", "Alumno", "Taller", "Similitud (%)", "Método", "Estado"])
    for d in docs:
        writer.writerow([
            d.get("fecha", ""),
            d.get("hora", ""),
            d.get("id_alumno", ""),
            d.get("nombre_alumno", ""),
            d.get("taller", ""),
            d.get("similitud_facial", d.get("similitud_aws", "")),
            d.get("metodo", ""),
            d.get("estado", "presente"),
        ])

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=reporte_asistencias_upiicsa.csv"},
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True, threaded=True)
