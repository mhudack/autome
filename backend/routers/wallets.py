"""Wallet & portfolio tracking API router."""

from typing import Optional, List
from datetime import datetime
from fastapi import APIRouter, HTTPException, Depends, Query
from pydantic import BaseModel, Field


def _serialize(rows):
    """Convert datetime fields to ISO strings for Pydantic."""
    result = []
    for r in rows:
        d = dict(r)
        for k, v in d.items():
            if isinstance(v, datetime):
                d[k] = v.isoformat()
        result.append(d)
    return result


def _serialize_one(r):
    if r is None:
        return None
    d = dict(r)
    for k, v in d.items():
        if isinstance(v, datetime):
            d[k] = v.isoformat()
    return d

from ..database import get_db_context
from ..auth.dependencies import require_auth, User

router = APIRouter(prefix="/api/wallets", tags=["wallets"])


# --- Models ---

class Wallet(BaseModel):
    id: int
    user_id: int
    name: str
    chain: str
    address: str
    wallet_type: Optional[str] = None
    notes: Optional[str] = None
    created_at: Optional[str] = None


class WalletCreate(BaseModel):
    name: str = Field(..., max_length=100)
    chain: str = Field(..., max_length=50)
    address: str = Field(..., max_length=200)
    wallet_type: Optional[str] = Field(None, max_length=50)
    notes: Optional[str] = None


class Holding(BaseModel):
    id: int
    wallet_id: int
    token_symbol: str
    token_name: Optional[str] = None
    token_address: Optional[str] = None
    token_standard: Optional[str] = None
    quantity: float
    cost_basis_usd: Optional[float] = None
    cost_basis_per_unit: Optional[float] = None
    current_price_usd: Optional[float] = None
    current_value_usd: Optional[float] = None
    pnl_usd: Optional[float] = None
    pnl_pct: Optional[float] = None
    last_updated: Optional[str] = None
    notes: Optional[str] = None
    wallet_name: Optional[str] = None
    chain: Optional[str] = None


class HoldingCreate(BaseModel):
    wallet_id: int
    token_symbol: str = Field(..., max_length=30)
    token_name: Optional[str] = Field(None, max_length=200)
    token_address: Optional[str] = Field(None, max_length=200)
    token_standard: Optional[str] = Field(None, max_length=30)
    quantity: float
    cost_basis_usd: Optional[float] = None
    cost_basis_per_unit: Optional[float] = None
    current_price_usd: Optional[float] = None
    notes: Optional[str] = None


class HoldingUpdate(BaseModel):
    token_symbol: Optional[str] = None
    token_name: Optional[str] = None
    token_address: Optional[str] = None
    token_standard: Optional[str] = None
    quantity: Optional[float] = None
    cost_basis_usd: Optional[float] = None
    cost_basis_per_unit: Optional[float] = None
    current_price_usd: Optional[float] = None
    notes: Optional[str] = None


class Trade(BaseModel):
    id: int
    wallet_id: int
    trade_date: str
    side: str
    token_in_symbol: Optional[str] = None
    token_in_amount: Optional[float] = None
    token_out_symbol: Optional[str] = None
    token_out_amount: Optional[float] = None
    price_usd: Optional[float] = None
    fee_usd: Optional[float] = None
    tx_hash: Optional[str] = None
    platform: Optional[str] = None
    notes: Optional[str] = None
    created_at: Optional[str] = None
    wallet_name: Optional[str] = None
    chain: Optional[str] = None


class TradeCreate(BaseModel):
    wallet_id: int
    trade_date: str
    side: str = Field(..., max_length=20)
    token_in_symbol: Optional[str] = Field(None, max_length=30)
    token_in_amount: Optional[float] = None
    token_out_symbol: Optional[str] = Field(None, max_length=30)
    token_out_amount: Optional[float] = None
    price_usd: Optional[float] = None
    fee_usd: Optional[float] = None
    tx_hash: Optional[str] = Field(None, max_length=200)
    platform: Optional[str] = Field(None, max_length=100)
    notes: Optional[str] = None


class PortfolioSummary(BaseModel):
    total_value_usd: float
    total_cost_basis_usd: float
    total_pnl_usd: float
    total_pnl_pct: float
    wallet_count: int
    holding_count: int
    trade_count: int


# --- Wallet endpoints ---

@router.get("/", response_model=List[Wallet])
def list_wallets(user: User = Depends(require_auth)):
    with get_db_context() as conn:
        rows = conn.execute(
            "SELECT * FROM wallets WHERE user_id = %s ORDER BY chain, name",
            (user.user_id,)
        ).fetchall()
        return _serialize(rows)


@router.post("/", response_model=Wallet)
def create_wallet(data: WalletCreate, user: User = Depends(require_auth)):
    with get_db_context() as conn:
        row = conn.execute("""
            INSERT INTO wallets (user_id, name, chain, address, wallet_type, notes)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING *
        """, (user.user_id, data.name, data.chain, data.address, data.wallet_type, data.notes)).fetchone()
        conn.commit()
        return _serialize_one(row)


@router.delete("/{wallet_id}")
def delete_wallet(wallet_id: int, user: User = Depends(require_auth)):
    with get_db_context() as conn:
        result = conn.execute(
            "DELETE FROM wallets WHERE id = %s AND user_id = %s",
            (wallet_id, user.user_id)
        )
        conn.commit()
        if result.rowcount == 0:
            raise HTTPException(404, "Wallet not found")
        return {"ok": True}


# --- Holdings endpoints ---

@router.get("/holdings", response_model=List[Holding])
def list_holdings(
    wallet_id: Optional[int] = None,
    user: User = Depends(require_auth)
):
    with get_db_context() as conn:
        if wallet_id:
            rows = conn.execute("""
                SELECT h.*, w.name as wallet_name, w.chain
                FROM holdings h JOIN wallets w ON h.wallet_id = w.id
                WHERE w.user_id = %s AND h.wallet_id = %s
                ORDER BY h.current_value_usd DESC NULLS LAST
            """, (user.user_id, wallet_id)).fetchall()
        else:
            rows = conn.execute("""
                SELECT h.*, w.name as wallet_name, w.chain
                FROM holdings h JOIN wallets w ON h.wallet_id = w.id
                WHERE w.user_id = %s
                ORDER BY h.current_value_usd DESC NULLS LAST
            """, (user.user_id,)).fetchall()
        return _serialize(rows)


@router.post("/holdings", response_model=Holding)
def create_holding(data: HoldingCreate, user: User = Depends(require_auth)):
    with get_db_context() as conn:
        wallet = conn.execute("SELECT id FROM wallets WHERE id = %s AND user_id = %s", (data.wallet_id, user.user_id)).fetchone()
        if not wallet:
            raise HTTPException(404, "Wallet not found")

        current_value = data.quantity * (data.current_price_usd or 0) if data.current_price_usd else None
        pnl = (current_value - data.cost_basis_usd) if (current_value and data.cost_basis_usd) else None
        pnl_pct = (pnl / data.cost_basis_usd * 100) if (pnl is not None and data.cost_basis_usd) else None

        row = conn.execute("""
            INSERT INTO holdings (wallet_id, token_symbol, token_name, token_address, token_standard,
                quantity, cost_basis_usd, cost_basis_per_unit, current_price_usd, current_value_usd,
                pnl_usd, pnl_pct, notes)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING *, NULL as wallet_name, NULL as chain
        """, (data.wallet_id, data.token_symbol, data.token_name, data.token_address,
              data.token_standard, data.quantity, data.cost_basis_usd, data.cost_basis_per_unit,
              data.current_price_usd, current_value, pnl, pnl_pct, data.notes)).fetchone()
        conn.commit()
        return _serialize_one(row)


@router.put("/holdings/{holding_id}", response_model=Holding)
def update_holding(holding_id: int, data: HoldingUpdate, user: User = Depends(require_auth)):
    with get_db_context() as conn:
        check = conn.execute("""
            SELECT h.id FROM holdings h JOIN wallets w ON h.wallet_id = w.id
            WHERE h.id = %s AND w.user_id = %s
        """, (holding_id, user.user_id)).fetchone()
        if not check:
            raise HTTPException(404, "Holding not found")

        updates = []
        values = []
        for field, val in data.dict(exclude_unset=True).items():
            updates.append(f"{field} = %s")
            values.append(val)

        if not updates:
            raise HTTPException(400, "No fields to update")

        values.append(holding_id)
        row = conn.execute(f"""
            UPDATE holdings SET {', '.join(updates)}, last_updated = NOW()
            WHERE id = %s
            RETURNING *, NULL as wallet_name, NULL as chain
        """, values).fetchone()
        row = _serialize_one(row)

        # Recalculate P&L
        if row['current_price_usd'] and row['quantity']:
            cv = row['quantity'] * row['current_price_usd']
            pnl = (cv - row['cost_basis_usd']) if row['cost_basis_usd'] else None
            pnl_pct = (pnl / row['cost_basis_usd'] * 100) if (pnl is not None and row['cost_basis_usd']) else None
            row = _serialize_one(conn.execute("""
                UPDATE holdings SET current_value_usd = %s, pnl_usd = %s, pnl_pct = %s WHERE id = %s
                RETURNING *, NULL as wallet_name, NULL as chain
            """, (cv, pnl, pnl_pct, holding_id)).fetchone())

        conn.commit()
        return row


@router.delete("/holdings/{holding_id}")
def delete_holding(holding_id: int, user: User = Depends(require_auth)):
    with get_db_context() as conn:
        result = conn.execute("""
            DELETE FROM holdings WHERE id IN (
                SELECT h.id FROM holdings h JOIN wallets w ON h.wallet_id = w.id
                WHERE h.id = %s AND w.user_id = %s
            )
        """, (holding_id, user.user_id))
        conn.commit()
        if result.rowcount == 0:
            raise HTTPException(404, "Holding not found")
        return {"ok": True}


# --- Trades endpoints ---

@router.get("/trades", response_model=List[Trade])
def list_trades(
    wallet_id: Optional[int] = None,
    limit: int = Query(100, ge=1, le=1000),
    user: User = Depends(require_auth)
):
    with get_db_context() as conn:
        if wallet_id:
            rows = conn.execute("""
                SELECT t.*, w.name as wallet_name, w.chain
                FROM trades t JOIN wallets w ON t.wallet_id = w.id
                WHERE w.user_id = %s AND t.wallet_id = %s
                ORDER BY t.trade_date DESC LIMIT %s
            """, (user.user_id, wallet_id, limit)).fetchall()
        else:
            rows = conn.execute("""
                SELECT t.*, w.name as wallet_name, w.chain
                FROM trades t JOIN wallets w ON t.wallet_id = w.id
                WHERE w.user_id = %s
                ORDER BY t.trade_date DESC LIMIT %s
            """, (user.user_id, limit)).fetchall()
        return _serialize(rows)


@router.post("/trades", response_model=Trade)
def create_trade(data: TradeCreate, user: User = Depends(require_auth)):
    with get_db_context() as conn:
        wallet = conn.execute("SELECT id FROM wallets WHERE id = %s AND user_id = %s", (data.wallet_id, user.user_id)).fetchone()
        if not wallet:
            raise HTTPException(404, "Wallet not found")

        row = conn.execute("""
            INSERT INTO trades (wallet_id, trade_date, side, token_in_symbol, token_in_amount,
                token_out_symbol, token_out_amount, price_usd, fee_usd, tx_hash, platform, notes)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING *, NULL as wallet_name, NULL as chain
        """, (data.wallet_id, data.trade_date, data.side, data.token_in_symbol,
              data.token_in_amount, data.token_out_symbol, data.token_out_amount,
              data.price_usd, data.fee_usd, data.tx_hash, data.platform, data.notes)).fetchone()
        conn.commit()
        return _serialize_one(row)


@router.delete("/trades/{trade_id}")
def delete_trade(trade_id: int, user: User = Depends(require_auth)):
    with get_db_context() as conn:
        result = conn.execute("""
            DELETE FROM trades WHERE id IN (
                SELECT t.id FROM trades t JOIN wallets w ON t.wallet_id = w.id
                WHERE t.id = %s AND w.user_id = %s
            )
        """, (trade_id, user.user_id))
        conn.commit()
        if result.rowcount == 0:
            raise HTTPException(404, "Trade not found")
        return {"ok": True}


# --- Summary ---

@router.get("/summary", response_model=PortfolioSummary)
def portfolio_summary(user: User = Depends(require_auth)):
    with get_db_context() as conn:
        wc = conn.execute("SELECT COUNT(*) as c FROM wallets WHERE user_id = %s", (user.user_id,)).fetchone()['c']

        hr = conn.execute("""
            SELECT COUNT(*) as c,
                   COALESCE(SUM(current_value_usd), 0) as tv,
                   COALESCE(SUM(cost_basis_usd), 0) as tc
            FROM holdings h JOIN wallets w ON h.wallet_id = w.id
            WHERE w.user_id = %s
        """, (user.user_id,)).fetchone()
        holding_count = hr['c']
        total_value = float(hr['tv'])
        total_cost = float(hr['tc'])

        tc = conn.execute("""
            SELECT COUNT(*) as c FROM trades t JOIN wallets w ON t.wallet_id = w.id
            WHERE w.user_id = %s
        """, (user.user_id,)).fetchone()['c']

        pnl = total_value - total_cost
        pnl_pct = (pnl / total_cost * 100) if total_cost > 0 else 0

        return PortfolioSummary(
            total_value_usd=total_value,
            total_cost_basis_usd=total_cost,
            total_pnl_usd=pnl,
            total_pnl_pct=pnl_pct,
            wallet_count=wc,
            holding_count=holding_count,
            trade_count=tc,
        )


# --- Snapshots (for chart) ---

class Snapshot(BaseModel):
    id: int
    snapshot_time: str
    total_value_usd: float
    total_cost_basis_usd: Optional[float] = None
    total_pnl_usd: Optional[float] = None
    holding_count: Optional[int] = None


@router.get("/snapshots", response_model=List[Snapshot])
def list_snapshots(
    days: int = Query(30, ge=1, le=365),
    user: User = Depends(require_auth)
):
    with get_db_context() as conn:
        rows = conn.execute("""
            SELECT * FROM portfolio_snapshots
            WHERE user_id = %s AND snapshot_time > NOW() - INTERVAL '%s days'
            ORDER BY snapshot_time ASC
        """, (user.user_id, days)).fetchall()
        return _serialize(rows)
