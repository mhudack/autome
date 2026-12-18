"""
Migration 020: Add Amazon orders table.

Stores order history synced from Amazon UK for tracking purchases.
"""

MIGRATION_VERSION = 20


def migrate(conn) -> None:
    """Run the migration."""
    print("  Creating amazon_orders table")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS amazon_orders (
            id SERIAL PRIMARY KEY,
            user_email VARCHAR(200) NOT NULL,
            order_id VARCHAR(100),
            order_date DATE,
            title TEXT NOT NULL,
            asin VARCHAR(20),
            category VARCHAR(200),
            price_amount DECIMAL(10,2),
            price_currency VARCHAR(3) DEFAULT 'GBP',
            quantity INTEGER DEFAULT 1,
            image_url TEXT,
            product_url TEXT,
            source VARCHAR(50) DEFAULT 'amazon_uk',
            created_at TIMESTAMP DEFAULT NOW(),
            updated_at TIMESTAMP DEFAULT NOW(),
            UNIQUE(user_email, order_id, asin)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_amazon_orders_user ON amazon_orders(user_email)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_amazon_orders_date ON amazon_orders(order_date DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_amazon_orders_asin ON amazon_orders(asin)")
    conn.commit()
    print(f"  Migration {MIGRATION_VERSION} complete")