import aiosqlite


async def init_db(db: aiosqlite.Connection) -> None:
    """Initialize database tables and indices."""
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS customers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            phones TEXT NOT NULL DEFAULT '[]',
            addresses TEXT NOT NULL DEFAULT '[]',
            notes TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    await db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_customers_name ON customers(name);
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id INTEGER,
            customer_name TEXT NOT NULL,
            customer_phone TEXT NOT NULL,
            shipping_address TEXT NOT NULL,
            items_text TEXT NOT NULL,
            total_amount INTEGER NOT NULL DEFAULT 0,
            cod_amount INTEGER NOT NULL DEFAULT 0,
            payment_method TEXT NOT NULL DEFAULT 'COD',
            status TEXT NOT NULL DEFAULT 'CHO_LAM' CHECK (
                status IN (
                    'CHO_LAM',
                    'DANG_LAM',
                    'DA_DONG_GOI',
                    'DA_TAO_DON',
                    'SHIPPER_DA_LAY',
                    'DA_GIAO',
                    'BOM_HANG',
                    'HUY_DON'
                )
            ),
            tracking_code TEXT,
            tape_quantity INTEGER,
            tapes_json TEXT,
            tape_genre_json TEXT,
            tape_artist_json TEXT,
            photo_file_ids TEXT NOT NULL DEFAULT '[]',
            raw_text TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_by_user_id INTEGER,
            created_by_name TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (customer_id) REFERENCES customers(id) ON DELETE SET NULL
        );
        """
    )
    async with db.execute("PRAGMA table_info(orders);") as cursor:
        cols = {row[1] for row in await cursor.fetchall()}
        if "created_by_user_id" not in cols:
            await db.execute("ALTER TABLE orders ADD COLUMN created_by_user_id INTEGER;")
        if "created_by_name" not in cols:
            await db.execute("ALTER TABLE orders ADD COLUMN created_by_name TEXT;")
        if "notes" not in cols:
            await db.execute("ALTER TABLE orders ADD COLUMN notes TEXT NOT NULL DEFAULT '';")
        if "tape_quantity" not in cols:
            await db.execute("ALTER TABLE orders ADD COLUMN tape_quantity INTEGER;")
        if "tapes_json" not in cols:
            await db.execute("ALTER TABLE orders ADD COLUMN tapes_json TEXT;")
        if "tape_genre_json" not in cols:
            await db.execute("ALTER TABLE orders ADD COLUMN tape_genre_json TEXT;")
        if "tape_artist_json" not in cols:
            await db.execute("ALTER TABLE orders ADD COLUMN tape_artist_json TEXT;")
    await db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_orders_customer_id ON orders(customer_id);
        """
    )
    await db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
        """
    )
    await db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_orders_created_at ON orders(created_at);
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS order_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL,
            user_id INTEGER,
            user_name TEXT,
            action TEXT NOT NULL CHECK (
                action IN ('CREATE', 'MUTATE', 'STATUS_CHANGE', 'TRACKING_UPDATE')
            ),
            changes_json TEXT NOT NULL DEFAULT '{}',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE
        );
        """
    )
    await db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_order_history_order_id ON order_history(order_id);
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS admin_users (
            telegram_id INTEGER PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            role TEXT NOT NULL CHECK (role IN ('SUPER_ADMIN', 'ADMIN', 'STAFF')),
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_active_at TIMESTAMP
        );
        """
    )
    async with db.execute("PRAGMA table_info(admin_users);") as cursor:
        admin_cols = {row[1] for row in await cursor.fetchall()}
        if "last_active_at" not in admin_cols:
            await db.execute("ALTER TABLE admin_users ADD COLUMN last_active_at TIMESTAMP;")
            await db.execute(
                "UPDATE admin_users SET last_active_at = CURRENT_TIMESTAMP WHERE last_active_at IS NULL;"
            )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS system_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL,
            remind_at TIMESTAMP NOT NULL,
            reminder_text TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'SENT', 'CANCELLED')),
            created_by_user_id INTEGER,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            sent_at TIMESTAMP,
            FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE CASCADE
        );
        """
    )
    await db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_reminders_status_remind_at ON reminders(status, remind_at);
        """
    )
    await db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_reminders_order_id ON reminders(order_id);
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS milestone_rules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            period TEXT NOT NULL CHECK (period IN ('week', 'month', 'year', 'all_time')),
            target_type TEXT NOT NULL CHECK (target_type IN ('order_count', 'revenue')),
            target_value INTEGER NOT NULL,
            only_delivered INTEGER NOT NULL DEFAULT 0,
            message_template TEXT NOT NULL,
            effect_enabled INTEGER NOT NULL DEFAULT 1,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS milestone_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rule_id INTEGER NOT NULL,
            period_key TEXT NOT NULL,
            current_value INTEGER NOT NULL,
            triggered_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (rule_id) REFERENCES milestone_rules(id) ON DELETE CASCADE,
            UNIQUE(rule_id, period_key)
        );
        """
    )
    await db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_milestone_logs_rule_period ON milestone_logs(rule_id, period_key);
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS feedbacks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            sender_name TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'new',
            admin_note TEXT NOT NULL DEFAULT '',
            decided_by INTEGER,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            decided_at TIMESTAMP,
            done_at TIMESTAMP
        );
        """
    )
    await db.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_feedbacks_status ON feedbacks(status);
        """
    )
    await db.commit()
