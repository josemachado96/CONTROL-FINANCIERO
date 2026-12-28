import json
import os
import smtplib
from datetime import datetime
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

import firebase_admin
from firebase_admin import credentials, firestore

SMTP_SERVER = "smtp.gmail.com"
SMTP_PORT = 465
GMAIL_USER = os.environ["GMAIL_USER"]
GMAIL_APP_PASSWORD = os.environ["GMAIL_APP_PASSWORD"]


def conectar_firestore():
    cred_dict = json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT_JSON"])
    if "private_key" in cred_dict:
        cred_dict["private_key"] = cred_dict["private_key"].replace("\\n", "\n")
    cred = credentials.Certificate(cred_dict)
    if not firebase_admin._apps:
        firebase_admin.initialize_app(cred)
    return firestore.client()


def enviar_correo(destinatario: str, asunto: str, cuerpo: str):
    msg = MIMEText(cuerpo, "plain", "utf-8")
    msg["Subject"] = asunto
    msg["From"] = GMAIL_USER
    msg["To"] = destinatario

    with smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT) as server:
        server.login(GMAIL_USER, GMAIL_APP_PASSWORD)
        server.sendmail(GMAIL_USER, [destinatario], msg.as_string())


def main():
    db = conectar_firestore()
    for doc in db.collection("perfiles_financieros").stream():
        data = doc.to_dict() or {}
        correo = str(data.get("correo", "")).strip()
        if not correo or "@" not in correo:
            continue

        zona_str = data.get("zona_horaria", "America/Guayaquil")
        try:
            hoy = datetime.now(ZoneInfo(zona_str)).date()
        except Exception:
            hoy = datetime.now(ZoneInfo("America/Guayaquil")).date()

        alertas = []

        # 1. Tarjetas de crédito (corte y límite de pago con dias_aviso individual)
        for t in data.get("tarjetas", []):
            nombre_t = str(t.get("nombre", "Tarjeta")).strip()
            dia_corte = int(t.get("dia_corte", 19))
            dia_pago = int(t.get("dia_pago", 10))
            dias_aviso = int(t.get("dias_aviso", 4))

            dif_corte = (dia_corte - hoy.day + 31) % 31
            dif_pago = (dia_pago - hoy.day + 31) % 31

            if 0 <= dif_corte <= dias_aviso:
                etq = "HOY" if dif_corte == 0 else f"en {dif_corte} día(s)"
                alertas.append(
                    f"- El día {dia_corte} es el corte de tu tarjeta {nombre_t} ({etq})."
                )
            if 0 <= dif_pago <= dias_aviso:
                etq = "HOY" if dif_pago == 0 else f"en {dif_pago} día(s)"
                alertas.append(
                    f"- El día {dia_pago} es el límite de pago de {nombre_t} ({etq})."
                )

        # 2. Préstamos pendientes (con Dias_Aviso individual)
        for pr in data.get("prestamos", []):
            pend = max(
                0.0,
                float(pr.get("Monto_Total", 0.0)) - float(pr.get("Monto_Pagado", 0.0)),
            )
            if pr.get("Pagado") or pend <= 0.009:
                continue

            fecha_p_str = str(pr.get("Fecha", "")).strip()
            dias_aviso_p = int(pr.get("Dias_Aviso", 4))
            if fecha_p_str:
                try:
                    f_p = datetime.strptime(fecha_p_str, "%Y-%m-%d").date()
                    dif_p = (f_p - hoy).days
                    if 0 <= dif_p <= dias_aviso_p:
                        etq = "HOY" if dif_p == 0 else f"en {dif_p} día(s)"
                        alertas.append(
                            f"- Préstamo ({pr.get('Tipo', '')}) con {pr.get('Persona', '')}: "
                            f"vence el {fecha_p_str} ({etq}) — pendiente ${pend:,.2f}."
                        )
                except Exception:
                    pass

        if alertas:
            cuerpo = (
                f"Hola {data.get('usuario', 'Usuario')},\n\n"
                "Capu te recuerda tus próximos vencimientos en FinanzaPro:\n\n"
                + "\n".join(alertas)
                + "\n\n¡Revisa tu panel para mantener tus cuentas al día!"
            )
            enviar_correo(
                correo,
                "FinanzaPro — Recordatorio de pagos y cortes",
                cuerpo,
            )
            print(f"Correo enviado a {correo}")


if __name__ == "__main__":
    main()
