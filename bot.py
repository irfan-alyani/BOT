import html
import logging
import os
import sqlite3
from datetime import datetime, timedelta

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

# ================== CONFIGURATION ==================
BOT_TOKEN = os.getenv("9151982199:AAEQZADTDe3lfjfe7PD298InDDO8utI4wRM")
CURRENCY = "Rs."
DB_NAME = os.getenv("DB_NAME", "/data/expense_tracker.db")
# ===================================================

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)


# ================== DATABASE FUNCTIONS ==================

def get_connection():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                type TEXT NOT NULL CHECK(type IN ('expense', 'income')),
                amount REAL NOT NULL,
                category TEXT NOT NULL,
                note TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_settings (
                user_id INTEGER PRIMARY KEY,
                monthly_budget REAL NOT NULL DEFAULT 0
            )
            """
        )
        conn.commit()


def add_transaction(user_id: int, tx_type: str, amount: float, category: str, note: str = "") -> int:
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO transactions (user_id, type, amount, category, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user_id, tx_type, amount, category, note.strip(), now_str),
        )
        conn.commit()
        return cursor.lastrowid


def delete_transaction(user_id: int, tx_id: int) -> bool:
    with get_connection() as conn:
        cursor = conn.execute(
            "DELETE FROM transactions WHERE id = ? AND user_id = ?",
            (tx_id, user_id),
        )
        conn.commit()
        return cursor.rowcount > 0


def set_monthly_budget(user_id: int, amount: float):
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO user_settings (user_id, monthly_budget)
            VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET monthly_budget = excluded.monthly_budget
            """,
            (user_id, amount),
        )
        conn.commit()


def get_monthly_budget(user_id: int) -> float:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT monthly_budget FROM user_settings WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        return float(row["monthly_budget"]) if row else 0.0


def get_report_data(user_id: int, start_dt: datetime, end_dt: datetime) -> dict:
    start_str = start_dt.strftime("%Y-%m-%d %H:%M:%S")
    end_str = end_dt.strftime("%Y-%m-%d %H:%M:%S")

    with get_connection() as conn:
        totals = conn.execute(
            """
            SELECT type, COALESCE(SUM(amount), 0) AS total, COUNT(*) AS cnt
            FROM transactions
            WHERE user_id = ? AND created_at BETWEEN ? AND ?
            GROUP BY type
            """,
            (user_id, start_str, end_str),
        ).fetchall()

        breakdown = conn.execute(
            """
            SELECT type, category, COALESCE(SUM(amount), 0) AS total
            FROM transactions
            WHERE user_id = ? AND created_at BETWEEN ? AND ?
            GROUP BY type, category
            ORDER BY total DESC
            """,
            (user_id, start_str, end_str),
        ).fetchall()

    income = 0.0
    expense = 0.0
    tx_count = 0

    for row in totals:
        tx_count += row["cnt"]
        if row["type"] == "income":
            income = float(row["total"])
        elif row["type"] == "expense":
            expense = float(row["total"])

    expense_by_cat = [
        (r["category"], float(r["total"])) for r in breakdown if r["type"] == "expense"
    ]
    income_by_cat = [
        (r["category"], float(r["total"])) for r in breakdown if r["type"] == "income"
    ]

    return {
        "income": income,
        "expense": expense,
        "net": income - expense,
        "tx_count": tx_count,
        "expense_by_cat": expense_by_cat,
        "income_by_cat": income_by_cat,
    }


def get_current_month_expense(user_id: int) -> float:
    now = datetime.now()
    start_dt = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end_dt = now.replace(hour=23, minute=59, second=59, microsecond=999999)
    return get_report_data(user_id, start_dt, end_dt)["expense"]


def get_balance_data(user_id: int) -> dict:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT type, COALESCE(SUM(amount), 0) AS total
            FROM transactions
            WHERE user_id = ?
            GROUP BY type
            """,
            (user_id,),
        ).fetchall()

    total_income = 0.0
    total_expense = 0.0
    for r in rows:
        if r["type"] == "income":
            total_income = float(r["total"])
        elif r["type"] == "expense":
            total_expense = float(r["total"])

    now = datetime.now()
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month_end = now.replace(hour=23, minute=59, second=59, microsecond=999999)
    month_data = get_report_data(user_id, month_start, month_end)
    budget = get_monthly_budget(user_id)

    return {
        "total_income": total_income,
        "total_expense": total_expense,
        "net_balance": total_income - total_expense,
        "month_income": month_data["income"],
        "month_expense": month_data["expense"],
        "monthly_budget": budget,
    }


def get_history(user_id: int, limit: int = 15):
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, type, amount, category, note, created_at
            FROM transactions
            WHERE user_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (user_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


# ================== BOT UI & CONSTANTS ==================

EXP_CATEGORY, EXP_AMOUNT, EXP_NOTE = range(3)
INC_CATEGORY, INC_AMOUNT, INC_NOTE = range(3, 6)
SET_BUDGET = 6

EXPENSE_CATEGORIES = [
    ("🍔 Food", "Food"),
    ("🚗 Travel", "Travel"),
    ("🛍️ Shopping", "Shopping"),
    ("🏠 Bills & Rent", "Bills & Rent"),
    ("📚 Education", "Education"),
    ("💊 Health", "Health"),
    ("🎮 Entertainment", "Entertainment"),
    ("📦 Other", "Other"),
]

INCOME_CATEGORIES = [
    ("💼 Salary", "Salary"),
    ("💻 Freelance", "Freelance"),
    ("🎁 Allowance/Gift", "Allowance"),
    ("📈 Business/Profit", "Business"),
    ("📦 Other", "Other"),
]


def main_menu_keyboard() -> ReplyKeyboardMarkup:
    keyboard = [
        ["➖ Add Expense", "➕ Add Income"],
        ["📊 Reports", "💰 Balance"],
        ["🎯 Set Budget", "📜 History"],
        ["❓ Help"],
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)


def build_category_keyboard(categories, prefix: str) -> InlineKeyboardMarkup:
    buttons = []
    row = []
    for label, value in categories:
        row.append(InlineKeyboardButton(label, callback_data=f"{prefix}:{value}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="conv_cancel")])
    return InlineKeyboardMarkup(buttons)


def skip_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("⏭️ Skip Note", callback_data="skip_note"),
                InlineKeyboardButton("❌ Cancel", callback_data="conv_cancel"),
            ]
        ]
    )


def cancel_only_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("❌ Cancel", callback_data="conv_cancel")]]
    )


def format_money(amount: float) -> str:
    return f"{CURRENCY} {amount:,.2f}"


def progress_bar(spent: float, budget: float, length: int = 10) -> str:
    if budget <= 0:
        return ""
    ratio = min(spent / budget, 1.0)
    filled = int(round(ratio * length))
    empty = length - filled
    pct = (spent / budget) * 100
    return f"[{'█' * filled}{'░' * empty}] {pct:.1f}%"


# ================== BASIC COMMANDS ==================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    name = html.escape(user.first_name or "Friend")
    text = (
        f"👋 <b>Welcome, {name}!</b>\n\n"
        "I am your <b>Expense Tracker Bot</b>.\n"
        "Use the menu buttons below to record expenses, track income, "
        "set your monthly budget, and view detailed reports.\n\n"
        "<i>Quick commands: /daily, /weekly, /15days, /monthly, /balance, /history</i>"
    )
    await update.message.reply_text(
        text, parse_mode="HTML", reply_markup=main_menu_keyboard()
    )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (
        "📖 <b>How to Use Expense Tracker Bot</b>\n\n"
        "• <b>➖ Add Expense</b> (<code>/expense</code>): Record spending with category & note.\n"
        "• <b>➕ Add Income</b> (<code>/income</code>): Record salary, freelance, etc.\n"
        "• <b>📊 Reports</b>: View Daily, Weekly (7 days), 15 Days, or Monthly reports.\n"
        "• <b>💰 Balance</b> (<code>/balance</code>): View total income, expenses & net balance.\n"
        "• <b>🎯 Set Budget</b> (<code>/budget</code>): Set a monthly expense limit & get alerts.\n"
        "• <b>📜 History</b> (<code>/history</code>): View your last 15 transactions.\n"
        "• <b>Delete entry</b>: Send <code>/delete &lt;ID&gt;</code> (e.g. <code>/delete 5</code>).\n"
        "• <b>Cancel action</b>: Send <code>/cancel</code> anytime."
    )
    await update.message.reply_text(
        text, parse_mode="HTML", reply_markup=main_menu_keyboard()
    )


# ================== ADD EXPENSE FLOW ==================

async def expense_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "💸 <b>Add Expense</b>\nSelect a category:",
        parse_mode="HTML",
        reply_markup=build_category_keyboard(EXPENSE_CATEGORIES, "exp_cat"),
    )
    return EXP_CATEGORY


async def expense_category_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    category = query.data.split(":", 1)[1]
    context.user_data["tx_category"] = category

    await query.edit_message_text(
        f"💸 Category: <b>{html.escape(category)}</b>\n\nEnter the expense amount (e.g. <code>500</code>):",
        parse_mode="HTML",
        reply_markup=cancel_only_keyboard(),
    )
    return EXP_AMOUNT


async def expense_amount_entered(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw = update.message.text.strip().replace(",", "")
    try:
        amount = float(raw)
        if amount <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "⚠️ Please enter a valid positive number (e.g., <code>250</code> or <code>1500.50</code>):",
            parse_mode="HTML",
            reply_markup=cancel_only_keyboard(),
        )
        return EXP_AMOUNT

    context.user_data["tx_amount"] = amount
    await update.message.reply_text(
        f"Amount: <b>{format_money(amount)}</b>\n\n"
        "Enter a short note/description (or press <b>Skip Note</b>):",
        parse_mode="HTML",
        reply_markup=skip_cancel_keyboard(),
    )
    return EXP_NOTE


async def _save_expense_and_reply(update: Update, context: ContextTypes.DEFAULT_TYPE, note: str, is_callback: bool):
    user_id = update.effective_user.id
    category = context.user_data.get("tx_category", "Other")
    amount = context.user_data.get("tx_amount", 0.0)

    tx_id = add_transaction(user_id, "expense", amount, category, note)

    msg = (
        f"✅ <b>Expense Recorded!</b> (ID: #{tx_id})\n"
        f"📂 Category: <b>{html.escape(category)}</b>\n"
        f"💵 Amount: <b>{format_money(amount)}</b>\n"
    )
    if note:
        msg += f"📝 Note: {html.escape(note)}\n"

    budget = get_monthly_budget(user_id)
    if budget > 0:
        month_spent = get_current_month_expense(user_id)
        pct = (month_spent / budget) * 100
        if month_spent > budget:
            over = month_spent - budget
            msg += (
                f"\n🚨 <b>BUDGET EXCEEDED!</b>\n"
                f"Spent this month: {format_money(month_spent)} / {format_money(budget)}\n"
                f"Over budget by: <b>{format_money(over)}</b>"
            )
        elif pct >= 80:
            remaining = budget - month_spent
            msg += (
                f"\n⚠️ <b>Budget Alert ({pct:.1f}% used):</b>\n"
                f"Remaining for this month: <b>{format_money(remaining)}</b>"
            )

    context.user_data.clear()
    if is_callback:
        await update.callback_query.edit_message_text(msg, parse_mode="HTML")
    else:
        await update.message.reply_text(
            msg, parse_mode="HTML", reply_markup=main_menu_keyboard()
        )
    return ConversationHandler.END


async def expense_note_entered(update: Update, context: ContextTypes.DEFAULT_TYPE):
    note = update.message.text.strip()
    return await _save_expense_and_reply(update, context, note, is_callback=False)


async def expense_note_skipped(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    return await _save_expense_and_reply(update, context, "", is_callback=True)


# ================== ADD INCOME FLOW ==================

async def income_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "💵 <b>Add Income</b>\nSelect a source/category:",
        parse_mode="HTML",
        reply_markup=build_category_keyboard(INCOME_CATEGORIES, "inc_cat"),
    )
    return INC_CATEGORY


async def income_category_chosen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    category = query.data.split(":", 1)[1]
    context.user_data["tx_category"] = category

    await query.edit_message_text(
        f"💵 Category: <b>{html.escape(category)}</b>\n\nEnter the income amount (e.g. <code>25000</code>):",
        parse_mode="HTML",
        reply_markup=cancel_only_keyboard(),
    )
    return INC_AMOUNT


async def income_amount_entered(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw = update.message.text.strip().replace(",", "")
    try:
        amount = float(raw)
        if amount <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "⚠️ Please enter a valid positive number (e.g., <code>10000</code>):",
            parse_mode="HTML",
            reply_markup=cancel_only_keyboard(),
        )
        return INC_AMOUNT

    context.user_data["tx_amount"] = amount
    await update.message.reply_text(
        f"Amount: <b>{format_money(amount)}</b>\n\n"
        "Enter a short note/description (or press <b>Skip Note</b>):",
        parse_mode="HTML",
        reply_markup=skip_cancel_keyboard(),
    )
    return INC_NOTE


async def _save_income_and_reply(update: Update, context: ContextTypes.DEFAULT_TYPE, note: str, is_callback: bool):
    user_id = update.effective_user.id
    category = context.user_data.get("tx_category", "Other")
    amount = context.user_data.get("tx_amount", 0.0)

    tx_id = add_transaction(user_id, "income", amount, category, note)

    msg = (
        f"✅ <b>Income Recorded!</b> (ID: #{tx_id})\n"
        f"📂 Category: <b>{html.escape(category)}</b>\n"
        f"💰 Amount: <b>{format_money(amount)}</b>\n"
    )
    if note:
        msg += f"📝 Note: {html.escape(note)}\n"

    context.user_data.clear()
    if is_callback:
        await update.callback_query.edit_message_text(msg, parse_mode="HTML")
    else:
        await update.message.reply_text(
            msg, parse_mode="HTML", reply_markup=main_menu_keyboard()
        )
    return ConversationHandler.END


async def income_note_entered(update: Update, context: ContextTypes.DEFAULT_TYPE):
    note = update.message.text.strip()
    return await _save_income_and_reply(update, context, note, is_callback=False)


async def income_note_skipped(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    return await _save_income_and_reply(update, context, "", is_callback=True)


# ================== BUDGET FLOW ==================

async def budget_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    current_budget = get_monthly_budget(user_id)
    month_spent = get_current_month_expense(user_id)

    info = "🎯 <b>Monthly Budget Settings</b>\n\n"
    if current_budget > 0:
        remaining = current_budget - month_spent
        info += (
            f"Current Budget: <b>{format_money(current_budget)}</b>\n"
            f"Spent This Month: <b>{format_money(month_spent)}</b>\n"
            f"Remaining: <b>{format_money(remaining)}</b>\n"
            f"Usage: <code>{progress_bar(month_spent, current_budget)}</code>\n\n"
        )
    else:
        info += f"No monthly budget is set yet.\nSpent This Month: <b>{format_money(month_spent)}</b>\n\n"

    info += "Enter your new monthly budget amount (or <code>0</code> to disable):"

    await update.message.reply_text(
        info, parse_mode="HTML", reply_markup=cancel_only_keyboard()
    )
    return SET_BUDGET


async def budget_amount_entered(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw = update.message.text.strip().replace(",", "")
    try:
        amount = float(raw)
        if amount < 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "⚠️ Please enter <code>0</code> or a valid positive number:",
            parse_mode="HTML",
            reply_markup=cancel_only_keyboard(),
        )
        return SET_BUDGET

    user_id = update.effective_user.id
    set_monthly_budget(user_id, amount)

    if amount == 0:
        msg = "🎯 Monthly budget alert has been <b>disabled</b>."
    else:
        spent = get_current_month_expense(user_id)
        msg = (
            f"✅ <b>Monthly Budget Updated!</b>\n\n"
            f"🎯 New Limit: <b>{format_money(amount)}</b>\n"
            f"💸 Spent This Month: <b>{format_money(spent)}</b>\n"
            f"📊 Usage: <code>{progress_bar(spent, amount)}</code>"
        )

    await update.message.reply_text(
        msg, parse_mode="HTML", reply_markup=main_menu_keyboard()
    )
    return ConversationHandler.END


# ================== CANCEL HANDLERS ==================

async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text(
        "❌ Action cancelled.", reply_markup=main_menu_keyboard()
    )
    return ConversationHandler.END


async def cancel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    context.user_data.clear()
    await query.edit_message_text("❌ Action cancelled.")
    return ConversationHandler.END


# ================== REPORTS ==================

def get_period_range(period: str):
    now = datetime.now()
    end_dt = now.replace(hour=23, minute=59, second=59, microsecond=999999)

    if period == "daily":
        title = "📅 Daily Report (Today)"
        start_dt = now.replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == "weekly":
        title = "📆 Weekly Report (Last 7 Days)"
        start_dt = (now - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == "15days":
        title = "🗓️ 15 Days Report (Last 15 Days)"
        start_dt = (now - timedelta(days=14)).replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        title = f"📊 Monthly Report ({now.strftime('%B %Y')})"
        start_dt = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    return title, start_dt, end_dt


def build_report_message(user_id: int, period: str) -> str:
    title, start_dt, end_dt = get_period_range(period)
    data = get_report_data(user_id, start_dt, end_dt)

    date_range_str = f"{start_dt.strftime('%d %b %Y')} — {end_dt.strftime('%d %b %Y')}"
    lines = [
        f"<b>{title}</b>",
        f"🕒 <i>{date_range_str}</i>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"➕ Total Income:  <b>{format_money(data['income'])}</b>",
        f"➖ Total Expense: <b>{format_money(data['expense'])}</b>",
        f"⚖️ Net Savings:   <b>{format_money(data['net'])}</b>",
        f"🧾 Transactions:  <b>{data['tx_count']}</b>",
    ]

    if data["expense_by_cat"]:
        lines.append("\n📂 <b>Expenses by Category:</b>")
        for cat, amt in data["expense_by_cat"]:
            pct = (amt / data["expense"] * 100) if data["expense"] > 0 else 0
            lines.append(f"  • {html.escape(cat)}: <b>{format_money(amt)}</b> ({pct:.1f}%)")

    if data["income_by_cat"]:
        lines.append("\n💼 <b>Income by Category:</b>")
        for cat, amt in data["income_by_cat"]:
            lines.append(f"  • {html.escape(cat)}: <b>{format_money(amt)}</b>")

    if period == "monthly":
        budget = get_monthly_budget(user_id)
        if budget > 0:
            lines.append("\n🎯 <b>Monthly Budget Status:</b>")
            lines.append(f"  Limit: {format_money(budget)}")
            lines.append(f"  <code>{progress_bar(data['expense'], budget)}</code>")

    if data["tx_count"] == 0:
        lines.append("\n<i>No transactions recorded in this period.</i>")

    return "\n".join(lines)


async def reports_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📅 Daily (Today)", callback_data="report:daily"),
                InlineKeyboardButton("📆 Weekly (7 Days)", callback_data="report:weekly"),
            ],
            [
                InlineKeyboardButton("🗓️ 15 Days", callback_data="report:15days"),
                InlineKeyboardButton("📊 Monthly", callback_data="report:monthly"),
            ],
        ]
    )
    await update.message.reply_text(
        "📊 <b>Select a Report Period:</b>",
        parse_mode="HTML",
        reply_markup=keyboard,
    )


async def report_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    period = query.data.split(":", 1)[1]
    msg = build_report_message(update.effective_user.id, period)

    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📅 Daily", callback_data="report:daily"),
                InlineKeyboardButton("📆 Weekly", callback_data="report:weekly"),
                InlineKeyboardButton("🗓️ 15 Days", callback_data="report:15days"),
                InlineKeyboardButton("📊 Monthly", callback_data="report:monthly"),
            ]
        ]
    )
    await query.edit_message_text(msg, parse_mode="HTML", reply_markup=keyboard)


async def daily_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(build_report_message(update.effective_user.id, "daily"), parse_mode="HTML")


async def weekly_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(build_report_message(update.effective_user.id, "weekly"), parse_mode="HTML")


async def fifteen_days_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(build_report_message(update.effective_user.id, "15days"), parse_mode="HTML")


async def monthly_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(build_report_message(update.effective_user.id, "monthly"), parse_mode="HTML")


# ================== BALANCE & HISTORY ==================

async def balance_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    b = get_balance_data(user_id)

    text = (
        "💰 <b>Overall Account Balance</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"➕ Total Income:   <b>{format_money(b['total_income'])}</b>\n"
        f"➖ Total Expenses: <b>{format_money(b['total_expense'])}</b>\n"
        f"🏦 <b>Net Balance:   {format_money(b['net_balance'])}</b>\n\n"
        f"📅 <b>This Month ({datetime.now().strftime('%B %Y')})</b>\n"
        f"  • Income:  {format_money(b['month_income'])}\n"
        f"  • Expense: {format_money(b['month_expense'])}\n"
    )

    if b["monthly_budget"] > 0:
        remaining = b["monthly_budget"] - b["month_expense"]
        text += (
            f"  • Budget:  {format_money(b['monthly_budget'])}\n"
            f"  • Left:    <b>{format_money(remaining)}</b>\n"
            f"  • <code>{progress_bar(b['month_expense'], b['monthly_budget'])}</code>"
        )
    else:
        text += "  • Budget:  <i>Not set (use 🎯 Set Budget)</i>"

    await update.message.reply_text(text, parse_mode="HTML")


async def history_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    rows = get_history(user_id, limit=15)

    if not rows:
        await update.message.reply_text(
            "📜 <b>Transaction History</b>\n\n<i>No transactions found yet.</i>",
            parse_mode="HTML",
        )
        return

    lines = ["📜 <b>Recent Transactions (Last 15)</b>\n"]
    for r in rows:
        icon = "➖" if r["type"] == "expense" else "➕"
        dt_short = datetime.strptime(r["created_at"], "%Y-%m-%d %H:%M:%S").strftime(
            "%d %b, %I:%M %p"
        )
        note_part = f" — <i>{html.escape(r['note'])}</i>" if r["note"] else ""
        lines.append(
            f"<code>#{r['id']}</code> {icon} <b>{format_money(r['amount'])}</b> "
            f"[{html.escape(r['category'])}]{note_part}\n"
            f"      🕒 {dt_short}"
        )

    lines.append("\n<i>To delete an entry, send:</i> <code>/delete ID</code>")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def delete_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Usage: <code>/delete &lt;ID&gt;</code> (check IDs in 📜 History).",
            parse_mode="HTML",
        )
        return

    try:
        tx_id = int(context.args[0].replace("#", ""))
    except ValueError:
        await update.message.reply_text("⚠️ Please provide a valid numeric ID.")
        return

    deleted = delete_transaction(update.effective_user.id, tx_id)
    if deleted:
        await update.message.reply_text(f"🗑️ Transaction <code>#{tx_id}</code> deleted.", parse_mode="HTML")
    else:
        await update.message.reply_text(f"⚠️ Transaction <code>#{tx_id}</code> not found.", parse_mode="HTML")


# ================== MAIN ==================

def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN environment variable is required.")
    os.makedirs(os.path.dirname(DB_NAME) or ".", exist_ok=True)

    init_db()
    app = ApplicationBuilder().token(BOT_TOKEN).build()

    expense_conv = ConversationHandler(
        entry_points=[
            CommandHandler("expense", expense_start),
            MessageHandler(filters.Regex("^➖ Add Expense$"), expense_start),
        ],
        states={
            EXP_CATEGORY: [
                CallbackQueryHandler(expense_category_chosen, pattern=r"^exp_cat:")
            ],
            EXP_AMOUNT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, expense_amount_entered)
            ],
            EXP_NOTE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, expense_note_entered),
                CallbackQueryHandler(expense_note_skipped, pattern=r"^skip_note$"),
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_command),
            CallbackQueryHandler(cancel_callback, pattern=r"^conv_cancel$"),
        ],
        allow_reentry=True,
    )

    income_conv = ConversationHandler(
        entry_points=[
            CommandHandler("income", income_start),
            MessageHandler(filters.Regex("^➕ Add Income$"), income_start),
        ],
        states={
            INC_CATEGORY: [
                CallbackQueryHandler(income_category_chosen, pattern=r"^inc_cat:")
            ],
            INC_AMOUNT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, income_amount_entered)
            ],
            INC_NOTE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, income_note_entered),
                CallbackQueryHandler(income_note_skipped, pattern=r"^skip_note$"),
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_command),
            CallbackQueryHandler(cancel_callback, pattern=r"^conv_cancel$"),
        ],
        allow_reentry=True,
    )

    budget_conv = ConversationHandler(
        entry_points=[
            CommandHandler("budget", budget_start),
            MessageHandler(filters.Regex("^🎯 Set Budget$"), budget_start),
        ],
        states={
            SET_BUDGET: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, budget_amount_entered)
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_command),
            CallbackQueryHandler(cancel_callback, pattern=r"^conv_cancel$"),
        ],
        allow_reentry=True,
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(expense_conv)
    app.add_handler(income_conv)
    app.add_handler(budget_conv)

    app.add_handler(MessageHandler(filters.Regex("^📊 Reports$"), reports_menu))
    app.add_handler(CallbackQueryHandler(report_callback, pattern=r"^report:"))
    app.add_handler(CommandHandler("daily", daily_command))
    app.add_handler(CommandHandler("weekly", weekly_command))
    app.add_handler(CommandHandler("15days", fifteen_days_command))
    app.add_handler(CommandHandler("monthly", monthly_command))

    app.add_handler(CommandHandler("balance", balance_command))
    app.add_handler(MessageHandler(filters.Regex("^💰 Balance$"), balance_command))
    app.add_handler(CommandHandler("history", history_command))
    app.add_handler(MessageHandler(filters.Regex("^📜 History$"), history_command))
    app.add_handler(CommandHandler("delete", delete_command))
    app.add_handler(MessageHandler(filters.Regex("^❓ Help$"), help_command))

    print("Bot is running... Press Ctrl+C to stop.")
    app.run_polling()


if __name__ == "__main__":
    main()
