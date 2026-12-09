"""
flask_app.py
============

Main Flask application entry point for the finance bot backend.

Sets up the Flask app, registers the ``api`` and ``bff`` Blueprints,
initializes the Telegram bot, and defines three webhook endpoints:

- ``/gmail-webhook`` — receives Gmail push notifications via Google Pub/Sub.
- ``/webhook`` — receives card transaction alerts from external apps (e.g. MacroDroid).
- ``/telegram`` — receives Telegram bot updates.
"""

import os
import base64
import json
import traceback
import telebot
from telebot import apihelper
from flask import Flask, request, jsonify
from flask_cors import CORS
from telebot import types
from dotenv import load_dotenv
from ai_parser import parser_service
from database_manager import (
    setup_database,
    is_email_processed,
    mark_email_processed,
    record_email_attempt,
    MAX_EMAIL_ATTEMPTS,
)
from telegram_bot import send_transaction_ui, register_handlers
from api_routes import api
from bff_routes import bff
from gmail_processor import GmailProcessor

load_dotenv()

USER_EMAILS = {
    os.getenv('PAYER_1_EMAIL'): os.getenv('PAYER_1', 'Payer1').lower(),
    os.getenv('PAYER_2_EMAIL'): os.getenv('PAYER_2', 'Payer2').lower(),
}

TELEGRAM_TOKEN = os.getenv('TELEGRAM_TOKEN')
MY_CHAT_ID = os.getenv('MY_CHAT_ID')

apihelper.proxy = {'https': 'http://proxy.server:3128'}
# PythonAnywhere's outbound proxy sometimes answers 503 for a moment; without a
# retry the button press is processed but the chat message never updates.
# Outages of 3+ seconds were seen (2026-12-09), so retry for ~15 seconds.
apihelper.RETRY_ON_ERROR = True
apihelper.MAX_RETRIES = 6
apihelper.RETRY_TIMEOUT = 3
bot = telebot.TeleBot(TELEGRAM_TOKEN, threaded=False)
app = Flask(__name__)
CORS(app)
app.register_blueprint(api, url_prefix='/api')
app.register_blueprint(bff, url_prefix='/api/bff')
setup_database()
register_handlers(bot)


def process_text_and_notify(raw_text: str, payer: str, chat_id: str = MY_CHAT_ID) -> str:
    """Parse raw text with the AI and send a Telegram confirmation UI if an expense is detected.

    :param raw_text: Raw text from an email, PDF, or card alert to classify.
    :param payer: Name of the person who made the transaction.
    :param chat_id: Telegram chat ID to send the UI to (defaults to ``MY_CHAT_ID``).
    :returns: ``'logged'`` if an expense was detected and the UI was sent,
              ``'not_expense'`` if the AI judged this to be no transaction, or
              ``'error'`` if the AI call failed. Only ``'error'`` is worth retrying.
    """
    enriched = parser_service.parse(raw_text)

    # An AI failure is not a verdict — never treat it as "not an expense".
    if enriched.get('error', False):
        return 'error'

    if not enriched.get('is_expense', False):
        return 'not_expense'

    send_transaction_ui(
        bot=bot,
        chat_id=chat_id,
        merchant=enriched['merchant'],
        amount=enriched['amount'],
        category=enriched['category'],
        payer=payer
    )
    return 'logged'


@app.route('/gmail-webhook', methods=['POST'])
def handle_gmail_push():
    """Receive and process a Gmail Pub/Sub push notification.

    Decodes the base64 message payload, identifies which user's inbox
    triggered the notification, fetches the latest email content, and
    passes it to the AI parser if it hasn't been processed already.
    """
    envelope = request.get_json()
    if not envelope: return "Bad Request", 400

    try:
        message = envelope.get('message', {})
        data_b64 = message.get('data')
        if not data_b64: return "OK", 200

        # Pub/Sub wraps the payload in base64-encoded JSON
        data_json = json.loads(base64.b64decode(data_b64).decode('utf-8'))
        email_address = data_json.get('emailAddress', '').lower()

        user_name = USER_EMAILS.get(email_address)
        if not user_name: return "OK", 200

        engine = GmailProcessor(user_name)
        pdf_results = engine.get_latest_email_pdf_content()

        if not pdf_results: return "OK", 200

        for item in pdf_results:
            msg_id = item.get('msg_id')
            if is_email_processed(msg_id): continue

            # Record the attempt before parsing, so a crash mid-parse still counts.
            attempts = record_email_attempt(msg_id)
            status = process_text_and_notify(item['text'], payer=user_name.capitalize())

            if status in ('logged', 'not_expense'):
                # Finished either way — marking both outcomes is what stops this
                # message being re-sent to the AI on every subsequent push.
                mark_email_processed(msg_id)
            elif attempts >= MAX_EMAIL_ATTEMPTS:
                # Out of retries. is_email_processed() now skips this message, so
                # warn the user rather than let a real receipt disappear silently.
                try:
                    bot.send_message(
                        MY_CHAT_ID,
                        f"⚠️ Couldn't parse a receipt in {user_name.capitalize()}'s inbox "
                        f"after {attempts} tries. Please add it manually with /add."
                    )
                except Exception as notify_error:
                    print(f"Failed to send give-up notice: {notify_error}")

        return "OK", 200
    except Exception as e:
        print(f"Webhook Error: {e}")
        return "Internal Error", 500


@app.route('/webhook', methods=['POST'])
def handle_card_app_alert():
    """Receive a transaction alert from an external card app (e.g. MacroDroid).

    Expects a JSON body with ``merchant``, ``amount``, and ``payer`` fields.
    Passes the data through the AI parser for consistent naming and categorization.
    """
    secret = os.getenv('WEBHOOK_SECRET')
    if secret and request.headers.get('X-Webhook-Secret') != secret:
        return jsonify({"status": "unauthorized"}), 401

    data = request.json
    if not data:
        return jsonify({"status": "error"}), 400

    raw_merchant = data.get('merchant', 'Unknown')
    amount = data.get('amount', '0.0')
    payer = data.get('payer', 'Card_User')

    try:
        process_text_and_notify(f"{raw_merchant} {amount}", payer=payer)
    except Exception as e:
        print(f"[WEBHOOK ERROR] Telegram failed for {raw_merchant} ₪{amount} ({payer}): {e}")

    return jsonify({"status": "success"}), 200


@app.route('/health', methods=['GET'])
def health_check():
    """Simple liveness probe for uptime monitoring services."""
    return jsonify({"status": "ok"}), 200


@app.route('/telegram', methods=['POST'])
def handle_telegram_updates():
    """Receive and dispatch a Telegram bot update.

    Entry point for the Telegram webhook on PythonAnywhere.
    Rejects non-JSON requests with a 403.
    """
    if request.headers.get('content-type') == 'application/json':
        json_string = request.get_data().decode('utf-8')
        update = types.Update.de_json(json_string)
        try:
            bot.process_new_updates([update])
        except Exception:
            # Always answer 200: on a 500 Telegram re-sends the same update for hours
            # and holds every later message (/add, button presses) behind it.
            traceback.print_exc()
        return 'OK', 200
    return "Unauthorized", 403


if __name__ == '__main__':
    # Used only for local debugging (PythonAnywhere uses the WSGI file)
    app.run(port=8000, debug=True)