import random
from dataclasses import dataclass, asdict
from typing import List, Dict, Optional, Any

import matplotlib.pyplot as plt
import streamlit as st


# =========================
# Config / State / Engine
# =========================

@dataclass
class Config:
    # Fees and mints in basis points (BPS = 1/100 of a percent)
    buy_fee_bps: int = 500          # 5% (روی توکن یا value بسته به منطق)
    sell_fee_bps: int = 500         # 5%
    owner_mint_bps_buy: int = 50    # 0.5% روی value خرید
    owner_mint_bps_sell: int = 50   # 0.5% روی value فروش
    referral_bps: int = 200         # 2% از توکن کاربر (خرید)

    # Loan parameters
    loans_enabled: bool = True
    loan_ltv_bps: int = 7000        # 70% LTV
    loan_interest_bps: int = 200    # 2% interest per loan period

    # Treasury model
    dual_treasury: bool = True      # اگر True: real + formula جدا
    initial_usd: float = 1.0
    initial_locked_tokens: float = 1.0

    # Simulation options
    price_floor: float = 0.0        # اگر خواستی کف قیمت تعریف کنی
    verbose: bool = False           # لاگ‌های ریز


@dataclass
class Loan:
    id: int
    collateral: float
    principal: float
    interest: float


@dataclass
class State:
    # Treasuries
    real_treasury: float
    formula_treasury: float

    # Supply
    circulating_supply: float
    locked_supply: float

    # Loans
    loans: List[Loan]
    next_loan_id: int = 1

    # History
    price_history: List[float] = None
    real_history: List[float] = None
    formula_history: List[float] = None
    supply_history: List[float] = None

    # Detailed tx log
    tx_log: List[Dict[str, Any]] = None

    def init_history(self):
        self.price_history = []
        self.real_history = []
        self.formula_history = []
        self.supply_history = []
        self.tx_log = []


class Engine:
    def __init__(self, config: Config):
        self.cfg = config
        self.state = State(
            real_treasury=config.initial_usd,
            formula_treasury=config.initial_usd,
            circulating_supply=0.0,
            locked_supply=config.initial_locked_tokens,
            loans=[]
        )
        self.state.init_history()
        self.record_state()

    # ---------- Helpers ----------

    def total_supply(self) -> float:
        return self.state.circulating_supply + self.state.locked_supply

    def price(self) -> float:
        ts = self.total_supply()
        if ts <= 0:
            raise ValueError("Total supply <= 0")
        treasury = self.state.formula_treasury if self.cfg.dual_treasury else self.state.real_treasury
        return treasury / ts

    def record_state(self):
        p = self.price()
        self.state.price_history.append(p)
        self.state.real_history.append(self.state.real_treasury)
        self.state.formula_history.append(self.state.formula_treasury)
        self.state.supply_history.append(self.total_supply())

    def log_tx(self, action: str, meta: Dict[str, Any]):
        entry = {
            "step": len(self.state.price_history) - 1,  # بعد از record_state
            "action": action,
            **meta
        }
        self.state.tx_log.append(entry)

    # ---------- Core operations ----------

    def buy(self, amount_usd: float):
        if amount_usd <= 0:
            return

        p_before = self.price()
        real_before = self.state.real_treasury
        formula_before = self.state.formula_treasury
        supply_before = self.total_supply()

        # پول وارد real_treasury
        self.state.real_treasury += amount_usd
        if self.cfg.dual_treasury:
            self.state.formula_treasury += amount_usd

        # raw tokens بدون مالیات
        raw_tokens = amount_usd / p_before

        # مالیات خرید → روی توکن
        user_tokens = raw_tokens * (1 - self.cfg.buy_fee_bps / 10000)

        # رفرال: درصدی از توکن کاربر
        referral_tokens = user_tokens * (self.cfg.referral_bps / 10000)

        # مالک: درصدی از value
        owner_tokens = (amount_usd * (self.cfg.owner_mint_bps_buy / 10000)) / p_before

        minted = user_tokens + referral_tokens + owner_tokens
        self.state.circulating_supply += minted

        if self.cfg.verbose:
            print(
                f"[BUY] amount={amount_usd:.4f}, price_before={p_before:.6f}, "
                f"user={user_tokens:.6f}, ref={referral_tokens:.6f}, owner={owner_tokens:.6f}"
            )

        self.record_state()
        self.log_tx("buy", {
            "amount_usd": amount_usd,
            "price_before": p_before,
            "price_after": self.state.price_history[-1],
            "real_before": real_before,
            "real_after": self.state.real_history[-1],
            "formula_before": formula_before,
            "formula_after": self.state.formula_history[-1],
            "supply_before": supply_before,
            "supply_after": self.state.supply_history[-1],
            "user_tokens": user_tokens,
            "referral_tokens": referral_tokens,
            "owner_tokens": owner_tokens,
        })

    def sell(self, amount_tokens: float):
        if amount_tokens <= 0:
            return
        if amount_tokens > self.state.circulating_supply:
            if self.cfg.verbose:
                print("[SELL] rejected, not enough circulating")
            return

        p_before = self.price()
        real_before = self.state.real_treasury
        formula_before = self.state.formula_treasury
        supply_before = self.total_supply()

        p = p_before
        value = amount_tokens * p

        # مالیات فروش روی value
        fee = value * (self.cfg.sell_fee_bps / 10000)
        payout = value - fee

        # استخر نقدینگی باید بتونه payout رو بده
        if payout > self.state.real_treasury:
            if self.cfg.verbose:
                print("[SELL] rejected, not enough real_treasury")
            return

        # خروجی از real_treasury
        self.state.real_treasury -= payout

        # اثر روی formula_treasury بستگی به مدل داره
        if self.cfg.dual_treasury:
            self.state.formula_treasury -= payout
            self.state.formula_treasury += fee

        # burn توکن‌ها
        self.state.circulating_supply -= amount_tokens

        # owner mint: درصدی از value به توکن
        owner_tokens = (value * (self.cfg.owner_mint_bps_sell / 10000)) / p
        self.state.circulating_supply += owner_tokens

        if self.cfg.verbose:
            print(
                f"[SELL] tokens={amount_tokens:.6f}, price={p:.6f}, "
                f"value={value:.4f}, payout={payout:.4f}, fee={fee:.4f}, owner={owner_tokens:.6f}"
            )

        self.record_state()
        self.log_tx("sell", {
            "amount_tokens": amount_tokens,
            "value_usd": value,
            "fee_usd": fee,
            "payout_usd": payout,
            "price_before": p_before,
            "price_after": self.state.price_history[-1],
            "real_before": real_before,
            "real_after": self.state.real_history[-1],
            "formula_before": formula_before,
            "formula_after": self.state.formula_history[-1],
            "supply_before": supply_before,
            "supply_after": self.state.supply_history[-1],
            "owner_tokens": owner_tokens,
        })

    def take_loan(self, collateral_tokens: float) -> Optional[int]:
        if not self.cfg.loans_enabled:
            return None
        if collateral_tokens <= 0:
            return None
        if collateral_tokens > self.state.circulating_supply:
            if self.cfg.verbose:
                print("[LOAN] rejected, not enough tokens")
            return None

        p_before = self.price()
        real_before = self.state.real_treasury
        formula_before = self.state.formula_treasury
        supply_before = self.total_supply()

        p = p_before
        collateral_value = collateral_tokens * p
        loan_amount = collateral_value * (self.cfg.loan_ltv_bps / 10000)
        interest = loan_amount * (self.cfg.loan_interest_bps / 10000)

        if loan_amount > self.state.real_treasury:
            if self.cfg.verbose:
                print("[LOAN] rejected, real_treasury too low")
            return None

        # خروج وام از real_treasury
        self.state.real_treasury -= loan_amount

        loan = Loan(
            id=self.state.next_loan_id,
            collateral=collateral_tokens,
            principal=loan_amount,
            interest=interest
        )
        self.state.next_loan_id += 1
        self.state.loans.append(loan)

        if self.cfg.verbose:
            print(
                f"[LOAN] id={loan.id}, coll={collateral_tokens:.6f}, "
                f"loan={loan_amount:.4f}, interest={interest:.4f}"
            )

        self.record_state()
        self.log_tx("loan", {
            "loan_id": loan.id,
            "collateral_tokens": collateral_tokens,
            "collateral_value": collateral_value,
            "loan_amount": loan_amount,
            "interest": interest,
            "price_before": p_before,
            "price_after": self.state.price_history[-1],
            "real_before": real_before,
            "real_after": self.state.real_history[-1],
            "formula_before": formula_before,
            "formula_after": self.state.formula_history[-1],
            "supply_before": supply_before,
            "supply_after": self.state.supply_history[-1],
        })
        return loan.id

    def repay_loan(self, loan_id: int):
        if not self.cfg.loans_enabled:
            return
        loan = next((l for l in self.state.loans if l.id == loan_id), None)
        if loan is None:
            if self.cfg.verbose:
                print("[REPAY] loan not found")
            return

        p_before = self.price()
        real_before = self.state.real_treasury
        formula_before = self.state.formula_treasury
        supply_before = self.total_supply()

        # بازپرداخت از دید سیستم: پول برمی‌گرده به خزانه
        self.state.real_treasury += loan.principal + loan.interest

        if self.cfg.dual_treasury:
            self.state.formula_treasury += loan.interest

        paid_total = loan.principal + loan.interest
        interest = loan.interest

        self.state.loans.remove(loan)

        if self.cfg.verbose:
            print(
                f"[REPAY] id={loan.id}, paid={paid_total:.4f}, "
                f"interest={interest:.4f}"
            )

        self.record_state()
        self.log_tx("repay", {
            "loan_id": loan.id,
            "paid_total": paid_total,
            "interest": interest,
            "price_before": p_before,
            "price_after": self.state.price_history[-1],
            "real_before": real_before,
            "real_after": self.state.real_history[-1],
            "formula_before": formula_before,
            "formula_after": self.state.formula_history[-1],
            "supply_before": supply_before,
            "supply_after": self.state.supply_history[-1],
        })

    def default_loan(self, loan_id: int):
        if not self.cfg.loans_enabled:
            return
        loan = next((l for l in self.state.loans if l.id == loan_id), None)
        if loan is None:
            if self.cfg.verbose:
                print("[DEFAULT] loan not found")
            return

        p_before = self.price()
        real_before = self.state.real_treasury
        formula_before = self.state.formula_treasury
        supply_before = self.total_supply()

        # وثیقه burn
        self.state.circulating_supply -= loan.collateral

        # sync استخر فرمولی با اثر وام
        if self.cfg.dual_treasury:
            self.state.formula_treasury -= loan.principal

        collateral_burned = loan.collateral
        principal = loan.principal

        self.state.loans.remove(loan)

        if self.cfg.verbose:
            print(
                f"[DEFAULT] id={loan.id}, burned_coll={collateral_burned:.6f}, "
                f"principal={principal:.4f}"
            )

        self.record_state()
        self.log_tx("default", {
            "loan_id": loan.id,
            "collateral_burned": collateral_burned,
            "principal": principal,
            "price_before": p_before,
            "price_after": self.state.price_history[-1],
            "real_before": real_before,
            "real_after": self.state.real_history[-1],
            "formula_before": formula_before,
            "formula_after": self.state.formula_history[-1],
            "supply_before": supply_before,
            "supply_after": self.state.supply_history[-1],
        })

    # ---------- High-level scenarios ----------

    def random_step_amount_range(self, min_usd: float, max_usd: float):
        """یک رفتار تصادفی شبیه کاربر با محدوده مبلغ خرید/فروش مشخص."""
        actions = ["buy", "sell"]
        if self.cfg.loans_enabled:
            actions += ["loan", "repay", "default"]

        action = random.choice(actions)

        if action == "buy":
            amount = random.uniform(min_usd, max_usd)
            self.buy(amount)

        elif action == "sell":
            unlocked = self.state.circulating_supply
            if unlocked > 0:
                p = self.price()
                usd_value = random.uniform(min_usd, max_usd)
                token_equiv = usd_value / p
                self.sell(token_equiv)

        elif action == "loan" and self.cfg.loans_enabled:
            unlocked = self.state.circulating_supply
            if unlocked > 0:
                coll = unlocked * random.uniform(0.01, 0.05)
                self.take_loan(coll)

        elif action == "repay" and self.state.loans:
            loan_id = random.choice(self.state.loans).id
            self.repay_loan(loan_id)

        elif action == "default" and self.state.loans:
            loan_id = random.choice(self.state.loans).id
            self.default_loan(loan_id)

    def run_daily_random(self, days: int = 90, tx_per_day: int = 10,
                         min_usd: float = 1.0, max_usd: float = 100.0):
        """روزانه tx_per_day تراکنش رندوم برای days روز، با مبلغ بین min_usd و max_usd."""
        for _ in range(days):
            for _ in range(tx_per_day):
                self.random_step_amount_range(min_usd, max_usd)

    # ---------- Analysis ----------

    def analyze(self) -> Dict:
        ph = self.state.price_history
        rh = self.state.real_history
        fh = self.state.formula_history
        sh = self.state.supply_history

        price_never_decreased = all(ph[i] >= ph[i - 1] for i in range(1, len(ph)))
        real_never_negative = all(r >= 0 for r in rh)
        formula_never_negative = all(f >= 0 for f in fh)
        supply_never_negative = all(s >= 0 for s in sh)

        drops = []
        for i in range(1, len(ph)):
            if ph[i] < ph[i - 1]:
                drops.append({
                    "step": i,
                    "price_before": ph[i - 1],
                    "price_after": ph[i],
                    "delta": ph[i] - ph[i - 1],
                })

        return {
            "config": asdict(self.cfg),
            "final_price": ph[-1],
            "initial_price": ph[0],
            "min_price": min(ph),
            "max_price": max(ph),
            "price_never_decreased": price_never_decreased,
            "real_never_negative": real_never_negative,
            "formula_never_negative": formula_never_negative,
            "supply_never_negative": supply_never_negative,
            "final_real_treasury": rh[-1],
            "final_formula_treasury": fh[-1],
            "final_total_supply": sh[-1],
            "loans_open": len(self.state.loans),
            "price_drops": drops,
        }

    # ---------- Visualization ----------

    def build_figure(self):
        fig, axs = plt.subplots(2, 2, figsize=(12, 8))

        axs[0, 0].plot(self.state.price_history)
        axs[0, 0].set_title("Price over time")
        axs[0, 0].set_xlabel("Steps")
        axs[0, 0].set_ylabel("Price")

        axs[0, 1].plot(self.state.real_history, label="Real")
        axs[0, 1].plot(self.state.formula_history, label="Formula")
        axs[0, 1].set_title("Treasuries over time")
        axs[0, 1].set_xlabel("Steps")
        axs[0, 1].set_ylabel("USD")
        axs[0, 1].legend()

        axs[1, 0].plot(self.state.supply_history)
        axs[1, 0].set_title("Total supply over time")
        axs[1, 0].set_xlabel("Steps")
        axs[1, 0].set_ylabel("Tokens")

        axs[1, 1].plot(self.state.price_history)
        axs[1, 1].set_title("Price (zoomed)")
        axs[1, 1].set_xlabel("Steps")
        axs[1, 1].set_ylabel("Price")

        plt.tight_layout()
        return fig


# =========================
# Streamlit Dashboard
# =========================

def run_dashboard():
    st.set_page_config(page_title="Token Economy Simulator", layout="wide")
    st.title("Token Economy Simulation")

    st.sidebar.header("Simulation Settings")

    days = st.sidebar.slider("Days (period)", 30, 365, 90, step=30)
    tx_per_day = st.sidebar.slider("Transactions per day", 1, 50, 10)
    min_usd = st.sidebar.number_input("Min USD per tx", 0.1, 1000.0, 1.0, step=0.5)
    max_usd = st.sidebar.number_input("Max USD per tx", 1.0, 5000.0, 100.0, step=1.0)

    st.sidebar.markdown("---")
    st.sidebar.subheader("Fees & Mints (BPS)")
    buy_fee_bps = st.sidebar.slider("Buy fee (bps)", 0, 1000, 500, step=50)
    sell_fee_bps = st.sidebar.slider("Sell fee (bps)", 0, 1000, 500, step=50)
    owner_buy_bps = st.sidebar.slider("Owner mint on buy (bps)", 0, 500, 50, step=10)
    owner_sell_bps = st.sidebar.slider("Owner mint on sell (bps)", 0, 500, 50, step=10)
    referral_bps = st.sidebar.slider("Referral mint (bps on user tokens)", 0, 1000, 200, step=50)

    st.sidebar.markdown("---")
    st.sidebar.subheader("Loans & Treasury")
    loans_enabled = st.sidebar.checkbox("Enable loans", value=False)
    dual_treasury = st.sidebar.checkbox("Use dual treasury (real + formula)", value=False)
    loan_ltv_bps = st.sidebar.slider("Loan LTV (bps)", 1000, 9000, 7000, step=250)
    loan_interest_bps = st.sidebar.slider("Loan interest (bps)", 0, 1000, 200, step=25)

    if st.sidebar.button("Run Simulation"):
        cfg = Config(
            buy_fee_bps=buy_fee_bps,
            sell_fee_bps=sell_fee_bps,
            owner_mint_bps_buy=owner_buy_bps,
            owner_mint_bps_sell=owner_sell_bps,
            referral_bps=referral_bps,
            loans_enabled=loans_enabled,
            loan_ltv_bps=loan_ltv_bps,
            loan_interest_bps=loan_interest_bps,
            dual_treasury=dual_treasury,
            initial_usd=1.0,
            initial_locked_tokens=1.0,
            verbose=False
        )

        eng = Engine(cfg)
        eng.run_daily_random(days=days, tx_per_day=tx_per_day,
                             min_usd=min_usd, max_usd=max_usd)
        result = eng.analyze()

        col1, col2 = st.columns([1, 2])

        with col1:
            st.subheader("Analysis Summary")
            st.write("**Key invariants**")
            st.write(f"- Price never decreased: `{result['price_never_decreased']}`")
            st.write(f"- Real treasury never negative: `{result['real_never_negative']}`")
            st.write(f"- Formula treasury never negative: `{result['formula_never_negative']}`")
            st.write(f"- Supply never negative: `{result['supply_never_negative']}`")

            st.write("**Final state**")
            st.write(f"- Initial price: {result['initial_price']:.6f}")
            st.write(f"- Final price: {result['final_price']:.6f}")
            st.write(f"- Min price: {result['min_price']:.6f}")
            st.write(f"- Max price: {result['max_price']:.6f}")
            st.write(f"- Final real treasury: {result['final_real_treasury']:.4f}")
            st.write(f"- Final formula treasury: {result['final_formula_treasury']:.4f}")
            st.write(f"- Final total supply: {result['final_total_supply']:.6f}")
            st.write(f"- Open loans: {result['loans_open']}")

            drops = result["price_drops"]
            if drops:
                st.error(f"Price decreased at {len(drops)} step(s).")
            else:
                st.success("Price never decreased.")

            st.write("**Config used**")
            st.json(result["config"])

        with col2:
            st.subheader("Simulation Charts")
            fig = eng.build_figure()
            st.pyplot(fig)

        st.markdown("---")
        st.subheader("Price drop details")

        drops = result["price_drops"]
        if drops:
            tx_log = eng.state.tx_log
            rows = []
            for d in drops:
                step = d["step"]
                tx = next((t for t in tx_log if t["step"] == step), None)
                if tx:
                    rows.append({
                        "step": step,
                        "action": tx["action"],
                        "price_before": tx.get("price_before"),
                        "price_after": tx.get("price_after"),
                        "delta": d["delta"],
                        "amount_usd": tx.get("amount_usd") or tx.get("value_usd"),
                        "amount_tokens": tx.get("amount_tokens") or tx.get("collateral_tokens"),
                    })
            if rows:
                st.table(rows[:30])
            else:
                st.write("No matching tx logs found for drops (unexpected).")
        else:
            st.write("No price drops occurred in this simulation.")

    else:
        st.info("تنظیمات را در سایدبار انتخاب کن و روی 'Run Simulation' بزن.")


if __name__ == "__main__":
    run_dashboard()
