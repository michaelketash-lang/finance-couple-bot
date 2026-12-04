
"""
telegram_bot.py
===============

Telegram bot UI and message handlers for the finance bot.

Provides a shared/personal split decision UI (with a payer switch) sent after each detected transaction,
a ``/add`` command for manual expense entry, and a callback handler that saves
the confirmed expense to the database.
"""

import uuid
from telebot import types
from ai_parser import parser_service
from database_manager import (
    add_expense, save_pending_txn, load_pending_txn, delete_pending_txn,
    cleanup_pending_txns, payer_names, canonical_payer,
)
from bff_routes import invalidate_cache


def _txn_message(txn: dict) -> str:
    return (
        f"💳 *New Transaction*\n\n"
        f"🏪 *Store:* `{txn['merchant']}`\n"
        f"💰 *Amount:* `₪{txn['amount']}`\n"
        f"📂 *Category:* `{txn['category']}`\n"
        f"👤 *Payer:* `{txn['payer']}`\n\n"
        f"*Split?*"
    )


def _txn_markup(txn_id: str) -> types.InlineKeyboardMarkup:
    # Only a short ID goes in the callback — Telegram caps callback data at 64 bytes.
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.add(
        types.InlineKeyboardButton("Shared 🏠", callback_data=f"shrd|{txn_id}"),
        types.InlineKeyboardButton("Personal 👤", callback_data=f"priv|{txn_id}"),
    )
    markup.add(types.InlineKeyboardButton("🔄 Switch payer", callback_data=f"swap|{txn_id}"))
    return markup


def send_transaction_ui(bot, chat_id: str | int, merchant: str, amount: float,
                        category: str, payer: str) -> None:
    """Send an inline keyboard message asking the user to choose a split type.

    The transaction waits in the ``pending_transactions`` table until a button is pressed.

    :param bot: The ``telebot.TeleBot`` instance to send the message with.
    :param chat_id: Telegram chat ID to send the message to.
    :param merchant: Merchant name extracted by the AI parser.
    :param amount: Transaction amount in ILS.
    :param category: Expense category assigned by the AI parser.
    :param payer: Who paid. A name that is not one of the two configured payers
                  (a Telegram first name, a card-app label) falls back to the first
                  payer; the "Switch payer" button corrects it.
    """
    cleanup_pending_txns()
    txn_id = uuid.uuid4().hex[:8]
    txn = {
        'merchant': str(merchant).strip(),
        'amount': float(amount),
        'category': str(category).strip(),
        'payer': canonical_payer(payer) or payer_names()[0],
    }
    save_pending_txn(txn_id, txn['merchant'], txn['amount'], txn['category'], txn['payer'])
    bot.send_message(chat_id, _txn_message(txn), reply_markup=_txn_markup(txn_id),
                     parse_mode="Markdown")


def register_handlers(bot) -> None:
    """Register all Telegram message and callback handlers on the bot instance.

    :param bot: The ``telebot.TeleBot`` instance to register handlers on.
    """

    @bot.message_handler(commands=['add'])
    def handle_manual_add(message):
        """Handle the ``/add`` command for manual expense entry.

        Parses the text after ``/add`` through the AI parser and sends
        the split decision UI if a valid amount is detected.
        """
        raw_text = message.text.replace('/add', '').strip()

        if not raw_text:
            bot.reply_to(message, "❌ Please provide details. Ex: `/add 50 Aroma`")
            return

        enriched = parser_service.parse(raw_text)

        if enriched['amount'] <= 0:
            bot.reply_to(
                message,
                "⚠️ *No amount detected.*\n"
                "Please include a price so I can log it correctly.\n"
                "Ex: `/add 45 Super-Pharm`",
                parse_mode="Markdown"
            )
            return

        send_transaction_ui(
            bot=bot,
            chat_id=message.chat.id,
            merchant=enriched['merchant'],
            amount=enriched['amount'],
            category=enriched['category'],
            payer=message.from_user.first_name
        )

    @bot.callback_query_handler(func=lambda call: True)
    def handle_ui_decision(call):
        """Handle the shared/personal button press from the transaction UI.

        Parses the ``|``-delimited callback payload, saves the expense to the
        database, and updates the original message to confirm the logged entry.
        """
        try:
            print(f"[DEBUG] Button Pressed! Raw Data received: {call.data}")

            data_parts = call.data.split('|')

            if len(data_parts) != 2:
                print(f"[ERROR] Unexpected callback format: {call.data}")
                return

            action, txn_id = data_parts
            txn = load_pending_txn(txn_id)

            if not txn:
                bot.answer_callback_query(call.id, "This button has expired. Please re-send the transaction.")
                return

            if action == "swap":
                first, second = payer_names()
                txn['payer'] = second if txn['payer'] == first else first
                save_pending_txn(txn_id, txn['merchant'], txn['amount'], txn['category'], txn['payer'])
                bot.edit_message_text(
                    chat_id=call.message.chat.id,
                    message_id=call.message.message_id,
                    text=_txn_message(txn),
                    reply_markup=_txn_markup(txn_id),
                    parse_mode="Markdown"
                )
                bot.answer_callback_query(call.id)
                return

            merchant       = txn['merchant']
            amount         = txn['amount']
            # The table rejects any category outside the list, so an off-list AI answer becomes 'Other'.
            category       = txn['category'] if txn['category'] in parser_service.SUPPORTED_CATEGORIES else 'Other'
            original_payer = txn['payer']
            db_split = "shared" if action == "shrd" else "personal"

            print(f"[DEBUG] Attempting to save: {merchant}, {amount}, {original_payer}, {db_split}")

            success = add_expense(
                merchant=merchant,
                amount=float(amount),
                payer=original_payer,
                split=db_split,
                category=category
            )

            if success:
                # Only now is it safe to forget the pending copy.
                delete_pending_txn(txn_id)
                invalidate_cache()
                print(f"[SUCCESS] Transaction saved to database.")
                bot.edit_message_text(
                    chat_id=call.message.chat.id,
                    message_id=call.message.message_id,
                    text=f"✅ *Logged for {original_payer}*\n🏪 {merchant}... | ₪{amount} | {db_split}",
                    parse_mode="Markdown"
                )
            else:
                print(f"[ERROR] database_manager.add_expense returned False.")
                # The pending copy is kept, so the same button can be pressed again.
                bot.answer_callback_query(call.id, "Couldn't save. Please press again.", show_alert=True)
                return

            bot.answer_callback_query(call.id)
        except Exception as e:
            print(f"[CRITICAL ERROR] In handle_ui_decision: {str(e)}")
            bot.answer_callback_query(call.id, "System Error. Check Logs.")