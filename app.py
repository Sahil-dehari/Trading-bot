"""Satoshi Signal Desk — Streamlit entrypoint."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone
from html import escape as html_escape
from typing import Any

import pandas as pd
import streamlit as st

st.set_page_config(
    page_title="Satoshi Signal Desk",
    page_icon="₿",
    layout="wide",
    initial_sidebar_state="expanded",
)

from signal_desk.analysis.brief import SignalBrief, build_signal_brief
from signal_desk.analysis.indicators import add_indicators, latest_indicator_snapshot
from signal_desk.analysis.sentiment import (
    SentimentResult,
    score_articles,
    sentiment_color,
)
from signal_desk.analysis.signals import (
    Signal,
    SignalOutcome,
    evaluate_outcomes,
    generate_signals,
    latest_actionable_signal,
)
from signal_desk.analysis.smc import SMCAnalysis, analyze_smc
from signal_desk.charts import build_dashboard_chart
from signal_desk.config import (
    APP_NAME,
    APP_VERSION,
    DEFAULT_TIMEFRAME,
    DISCLAIMER,
    LABEL_TO_TIMEFRAME,
    NEWS_LOOKBACK_DAYS,
    TIMEFRAME_CODES,
    TIMEFRAME_LABELS,
    get_secret,
    load_settings,
    reset_settings,
    save_settings,
    timeframe_label,
    timeframe_short,
    with_updates,
)
from signal_desk.export import build_brief_csv, build_signal_pdf, build_signals_csv
from signal_desk.data.market import (
    MarketDataError,
    Quote,
    fetch_candles,
    fetch_quote,
)
from signal_desk.data.news import NewsResult, fetch_news
from signal_desk.storage import load_signals, save_signals
from signal_desk.tradingview import pine_scripts
from signal_desk.ui import (
    app_header,
    disclaimer,
    empty_state,
    inject_css,
    metric_grid,
    news_cards,
    ranked_signals_panel,
    section_header,
    sentiment_gauge,
    signal_analysis_panel,
    signal_panel,
)


@st.cache_data(ttl=900, show_spinner=False)
def cached_candles(symbol: str, range_: str, timeframe: str):
    from signal_desk.config import Settings

    temp = Settings(symbol=symbol, fetch_range=range_, timeframe=timeframe).normalized()
    return fetch_candles(temp)


@st.cache_data(ttl=300, show_spinner=False)
def cached_quote() -> Quote:
    from signal_desk.data.market import fetch_coingecko_quote

    return fetch_coingecko_quote()


@st.cache_data(ttl=1800, show_spinner=False)
def cached_news(api_key: str) -> NewsResult:
    return fetch_news(api_key)


def main() -> None:
    inject_css()
    if st.session_state.pop("_reset_widgets", False):
        for key in list(st.session_state.keys()):
            if key.startswith(("s_", "set_")) or key == "strategy_rules_editor":
                del st.session_state[key]
    # A form submit can change a value that also backs a sidebar widget. Widget
    # state wins over the model, so apply the saved value before the widget is
    # instantiated on the next run.
    if "_auto_refresh_sync" in st.session_state:
        st.session_state["s_auto_refresh"] = st.session_state.pop("_auto_refresh_sync")
    settings = st.session_state.setdefault("settings", load_settings())
    st.session_state.setdefault("news_api_key", get_secret("NEWS_API_KEY"))
    st.session_state.setdefault("seen_signal_keys", set())

    _render_sidebar_controls(settings)
    # The sidebar can persist a change (e.g. auto-refresh); use the latest model
    # for the rest of this run so widgets and data agree immediately.
    settings = st.session_state.get("settings", settings)
    _enable_auto_refresh(settings)

    with st.spinner(f"Connecting to free BTC {timeframe_short(settings.timeframe)} candles…"):
        try:
            candles, warnings = cached_candles(
                settings.symbol, settings.fetch_range, settings.timeframe
            )
        except MarketDataError as exc:
            _render_sidebar_status(None, None, None, 0)
            st.error(str(exc))
            st.info(
                "Yahoo Finance and CoinGecko are both public endpoints and can throttle "
                "requests. Wait a minute, press Refresh data, or run the app on a network "
                "where those hosts are reachable."
            )
            disclaimer(DISCLAIMER)
            return

    try:
        quote = cached_quote()
    except MarketDataError:
        try:
            quote = fetch_quote(settings, candles)
        except MarketDataError:
            last = candles.iloc[-1]
            quote = Quote(
                symbol=settings.symbol,
                price=float(last["close"]),
                change_24h=None,
                market_cap=None,
                volume_24h=float(last.get("volume", 0)),
                last_updated=candles.index[-1].isoformat(),
                source="Last candle close",
                fallback=True,
            )

    df = add_indicators(candles, settings)
    smc = analyze_smc(df, settings)
    snapshot = latest_indicator_snapshot(df)

    news = cached_news(st.session_state.news_api_key)
    sentiment = score_articles(news.articles)

    generated = generate_signals(
        df,
        smc,
        settings,
        sentiment_score=sentiment.score,
        sentiment_label=sentiment.label,
    )

    db_error: str | None = None
    inserted = 0
    try:
        inserted = save_signals(generated)
        history = load_signals(
            symbol=settings.symbol,
            timeframe=settings.timeframe,
            start=pd.Timestamp(df.index[0]).isoformat(),
            limit=1000,
        )
    except Exception as exc:  # SQLite should never take down the dashboard.
        db_error = f"Signal persistence unavailable: {exc}"
        history = list(generated)

    history_ascending = sorted(history, key=lambda item: item.bar_time)
    outcomes = evaluate_outcomes(history_ascending, df)
    active_signal, active_outcome = latest_actionable_signal(
        history_ascending, outcomes, df
    )
    if active_signal is None and generated:
        active_signal, active_outcome = latest_actionable_signal(
            sorted(generated, key=lambda item: item.bar_time), outcomes, df
        )

    brief = build_signal_brief(
        df,
        smc,
        settings,
        signal=active_signal,
        outcome=active_outcome,
        sentiment_score=sentiment.score,
        sentiment_label=sentiment.label,
    )

    _render_sidebar_status(candles, quote, news, history_count=len(history))
    _notify_new_signal(active_signal, inserted, settings)

    tabs = st.tabs(["Dashboard", "Signals", "News", "Strategy", "Settings"])
    with tabs[0]:
        _render_dashboard(
            settings=settings,
            quote=quote,
            df=df,
            smc=smc,
            snapshot=snapshot,
            sentiment=sentiment,
            news=news,
            active_signal=active_signal,
            active_outcome=active_outcome,
            brief=brief,
            warnings=warnings,
            db_error=db_error,
        )
    with tabs[1]:
        _render_signals_tab(settings, history, outcomes, db_error)
    with tabs[2]:
        _render_news_tab(settings, news, sentiment)
    with tabs[3]:
        _render_strategy_tab(settings, snapshot, quote)
    with tabs[4]:
        _render_settings_tab(settings, news, len(history))

    disclaimer(DISCLAIMER)


def _enable_auto_refresh(settings) -> None:
    if not settings.auto_refresh:
        return
    try:
        from streamlit_autorefresh import st_autorefresh
    except ImportError:
        return
    st_autorefresh(
        interval=max(5, int(settings.refresh_minutes)) * 60 * 1000,
        limit=None,
        key="signal-desk-auto-refresh",
    )


def _render_sidebar_controls(settings) -> None:
    """Brand, market/timeframe pickers and refresh controls.

    This runs before the data fetch so a timeframe change restarts the run with
    the new interval instead of displaying one stale frame first.
    """
    with st.sidebar:
        st.markdown(
            """
<div class="sd-sidebar-brand">
  <div class="sd-sidebar-logo">₿</div>
  <div>
    <div class="sd-sidebar-title">Satoshi Signal Desk</div>
    <div class="sd-sidebar-sub">BTC pattern terminal</div>
  </div>
</div>
            """,
            unsafe_allow_html=True,
        )
        st.selectbox(
            "Market",
            ["Bitcoin · BTC/USD"],
            index=0,
            help="This first build is BTC-only. The data and signal layers are instrument-agnostic.",
        )
        codes = list(TIMEFRAME_CODES)
        current = settings.timeframe if settings.timeframe in TIMEFRAME_LABELS else DEFAULT_TIMEFRAME
        selected = st.selectbox(
            "Timeframe",
            [TIMEFRAME_LABELS[code] for code in codes],
            index=codes.index(current),
            key="s_timeframe",
            help=(
                "Scalp (1m/5m/15m), intraday (1h), swing (4h/1D) and position (1W). "
                "Indicators, SMC and the signal journal all run on the selected timeframe."
            ),
        )
        if selected != TIMEFRAME_LABELS[current]:
            code = LABEL_TO_TIMEFRAME[selected]
            updated = with_updates(settings, timeframe=code)
            save_settings(updated)
            st.session_state.settings = updated
            st.session_state["seen_signal_keys"] = set()
            st.cache_data.clear()
            st.toast(f"Timeframe switched to {selected}.", icon="⏱️")
            st.rerun()
        st.caption(
            f"{timeframe_label(settings.timeframe)} candles · "
            "HDFC Bank (HDFCBANK.BO) is the next adapter."
        )

        auto_refresh = st.toggle(
            "Auto-refresh",
            value=settings.auto_refresh,
            key="s_auto_refresh",
            help=f"Reloads the app every {settings.refresh_minutes} minutes.",
        )
        if auto_refresh != settings.auto_refresh:
            updated = with_updates(settings, auto_refresh=auto_refresh)
            save_settings(updated)
            st.session_state.settings = updated

        if st.button("↻ Refresh data now", width="stretch"):
            st.cache_data.clear()
            st.session_state["seen_signal_keys"] = set()
            st.rerun()

        st.divider()
        st.caption(
            f"Risk per trade: ${settings.risk_amount:,.0f} · "
            f"SL {settings.sl_atr_mult:g}× ATR · TP {settings.tp1_atr_mult:g}× / "
            f"{settings.tp2_atr_mult:g}× ATR"
        )


def _render_sidebar_status(
    candles: pd.DataFrame | None,
    quote: Quote | None,
    news: NewsResult | None,
    history_count: int = 0,
) -> None:
    with st.sidebar:
        st.divider()
        if candles is not None:
            source = candles.attrs.get("source", "unknown")
            intraday = (
                len(candles) > 1
                and (candles.index[-1] - candles.index[-2]).total_seconds() < 86_400
            )
            last_bar = candles.index[-1].strftime(
                "%d %b %Y %H:%M" if intraday else "%d %b %Y"
            )
            synthetic = candles.attrs.get("synthetic", False)
            st.markdown(
                f"""
<div class="sd-status">Data <b>{source}</b></div>
<div class="sd-status">Last candle <b>{last_bar} UTC</b></div>
<div class="sd-status">Journal <b>{history_count} signals</b></div>
<div class="sd-status">News <b>{news.status if news else 'loading'}</b></div>
                """,
                unsafe_allow_html=True,
            )
            if synthetic:
                st.warning("Synthetic OHLC fallback is active. SMC geometry is approximate.")
        if quote is not None:
            st.caption(
                f"Quote: {quote.source} · {quote.last_updated[:16].replace('T', ' ')} UTC"
            )
        st.divider()
        st.caption(
            "Free data: Yahoo Finance OHLC, CoinGecko spot/history, optional NewsAPI. "
            "No API key is required for the chart."
        )
        st.caption("⚠ Educational research only. Not financial advice.")


def _notify_new_signal(
    active_signal: Signal | None, inserted: int, settings
) -> None:
    if not settings.in_app_alerts:
        return
    if inserted:
        st.toast(f"{inserted} new signal(s) added to the journal.", icon="📌")
    if active_signal is None:
        return
    seen = st.session_state.setdefault("seen_signal_keys", set())
    if active_signal.key not in seen:
        seen.add(active_signal.key)
        st.toast(
            f"{active_signal.side} setup on BTC at ${active_signal.entry:,.0f}",
            icon="🟢" if active_signal.is_long else "🔴",
        )


def _risk_calculator(
    settings,
    snapshot: dict[str, float | None],
    price: float,
    signal: Signal | None,
) -> tuple[float, float]:
    """Interactive position-sizing calculator based on capital and risk percent."""
    section_header(
        "Risk management calculator",
        "capital × risk percent ÷ stop distance",
    )
    left, right = st.columns([0.4, 0.6], gap="large")
    with left:
        capital = st.number_input(
            "Total capital ($)",
            min_value=100.0,
            max_value=100_000_000.0,
            value=10_000.0,
            step=500.0,
            key="risk_capital",
            help="Paper account size used only for this calculator; it is not written to settings.",
        )
        risk_percent = st.selectbox(
            "Risk per trade",
            [0.5, 1.0, 2.0],
            index=1,
            format_func=lambda value: f"{value:g}% of capital",
            key="risk_pct",
            help="Most position-sizing guides suggest 0.5-2% per trade. 1% is the default.",
        )
        if signal is not None:
            entry = float(signal.entry)
            stop_distance = abs(float(signal.entry) - float(signal.stop_loss))
            stop_price = float(signal.stop_loss)
            tp1_price, tp2_price = float(signal.tp1), float(signal.tp2)
            basis = "active setup levels"
        else:
            atr = snapshot.get("atr") or price * 0.01
            stop_distance = float(atr) * settings.sl_atr_mult
            entry = price
            stop_price = price - stop_distance
            tp1_price = price + float(atr) * settings.tp1_atr_mult
            tp2_price = price + float(atr) * settings.tp2_atr_mult
            basis = "current spot + ATR"
        max_loss = capital * risk_percent / 100
        quantity = max_loss / stop_distance if stop_distance else 0.0
        notional = quantity * entry
        st.markdown(
            f'<div class="sd-rule">Using <b>{html_escape(str(basis))}</b>. '
            f"Max loss <b>${max_loss:,.2f}</b> · stop <b>${stop_price:,.2f}</b> · "
            f"TP1/TP2 <b>${tp1_price:,.2f}</b> / <b>${tp2_price:,.2f}</b>.</div>",
            unsafe_allow_html=True,
        )
    with right:
        metric_grid(
            [
                {
                    "label": "Max loss allowed",
                    "value": f"${max_loss:,.0f}",
                    "sub": f"{risk_percent:g}% of ${capital:,.0f}",
                    "tone": "tone-red",
                },
                {
                    "label": "Stop distance",
                    "value": f"${stop_distance:,.2f}",
                    "sub": f"{settings.sl_atr_mult:g}× ATR" if signal is None else "signal entry − stop",
                    "tone": "tone-amber",
                },
                {
                    "label": "Position size",
                    "value": f"{quantity:.6f}",
                    "sub": "BTC / units at entry",
                    "tone": "tone-cyan",
                },
                {
                    "label": "Notional value",
                    "value": f"${notional:,.0f}",
                    "sub": f"entry ${entry:,.2f}",
                    "tone": "tone-green",
                },
                {
                    "label": "Margin (10×)",
                    "value": f"${notional / 10:,.0f}",
                    "sub": "illustrative futures leverage",
                    "tone": "tone-muted",
                },
            ]
        )
    return float(capital), float(risk_percent)


def _analysis_exports(
    brief: SignalBrief,
    settings,
    capital: float,
    risk_percent: float,
) -> None:
    """PDF and CSV downloads for the live analysis card."""
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    tf = timeframe_short(settings.timeframe).replace(" ", "")
    left, right, note = st.columns([0.24, 0.24, 0.52])
    with left:
        st.download_button(
            "⬇ Signal report (PDF)",
            data=build_signal_pdf(
                brief,
                settings,
                capital=capital,
                risk_percent=risk_percent,
            ),
            file_name=f"btc-{tf}-signal-{stamp}.pdf",
            mime="application/pdf",
            width="stretch",
            key="analysis_pdf_download",
        )
    with right:
        st.download_button(
            "⬇ Signal details (CSV)",
            data=build_brief_csv(brief),
            file_name=f"btc-{tf}-signal-{stamp}.csv",
            mime="text/csv",
            width="stretch",
            key="analysis_csv_download",
        )
    with note:
        st.caption(
            "The PDF captures the live verdict, confluence reasons, trade levels, "
            "the calculator sizing and news context for manual record-keeping."
        )


def _render_dashboard(
    *,
    settings,
    quote: Quote,
    df: pd.DataFrame,
    smc: SMCAnalysis,
    snapshot: dict[str, float | None],
    sentiment: SentimentResult,
    news: NewsResult,
    active_signal: Signal | None,
    active_outcome: SignalOutcome | None,
    brief: SignalBrief,
    warnings: list[str],
    db_error: str | None,
) -> None:
    app_header(settings, quote)
    if warnings:
        for warning in warnings:
            st.warning(warning, icon="⚠️")
    if db_error:
        st.warning(db_error, icon="🗄️")

    section_header(
        "Live trading signal analysis",
        f"{timeframe_label(settings.timeframe)} · indicators · SMC · news · risk",
    )
    signal_analysis_panel(brief)
    capital, risk_percent = _risk_calculator(
        settings, snapshot, float(brief.price), active_signal
    )
    _analysis_exports(brief, settings, capital, risk_percent)

    rsi = snapshot.get("rsi")
    macd_hist = snapshot.get("macd_hist")
    atr = snapshot.get("atr")
    atr_pct = snapshot.get("atr_pct")
    vwap = snapshot.get("vwap")
    price = snapshot.get("close") or quote.price
    ma_mid = snapshot.get("ma_mid")
    if rsi is None or macd_hist is None or atr is None:
        empty_state("Not enough usable candles to calculate indicators yet.")
        return

    if rsi <= settings.rsi_oversold:
        rsi_badge, rsi_tone = "OVERSOLD", "tone-green"
    elif rsi >= settings.rsi_overbought:
        rsi_badge, rsi_tone = "OVERBOUGHT", "tone-red"
    else:
        rsi_badge, rsi_tone = "NEUTRAL", "tone-amber"
    macd_tone = "tone-green" if macd_hist > 0 else "tone-red"
    vwap_gap = ((price / vwap) - 1) * 100 if vwap else 0
    sentiment_tone = (
        "tone-green"
        if sentiment.score > 0.5
        else "tone-red"
        if sentiment.score < -0.5
        else "tone-muted"
    )
    metric_grid(
        [
            {
                "label": f"RSI {settings.rsi_period}",
                "badge": rsi_badge,
                "value": f"{rsi:.1f}",
                "sub": f"{'Recovering' if rsi < 50 else 'Elevated'} · 30 / 70 bands",
                "tone": rsi_tone,
            },
            {
                "label": "MACD histogram",
                "badge": "BULL" if macd_hist > 0 else "BEAR",
                "value": f"{macd_hist:+,.2f}",
                "sub": "Momentum confirmation filter",
                "tone": macd_tone,
            },
            {
                "label": f"ATR {settings.atr_period}",
                "badge": "VOLATILITY",
                "value": f"${atr:,.0f}",
                "sub": f"{(atr_pct or 0):.2f}% of price · sets SL / TP",
                "tone": "tone-cyan",
            },
            {
                "label": f"VWAP {settings.vwap_window}D",
                "badge": "ABOVE" if price > (vwap or price) else "BELOW",
                "value": f"${vwap:,.0f}" if vwap else "—",
                "sub": f"Price {vwap_gap:+.2f}% vs VWAP",
                "tone": "tone-green" if vwap_gap >= 0 else "tone-red",
            },
            {
                "label": "News sentiment",
                "badge": "7D",
                "value": f"{sentiment.score:+.2f}",
                "sub": f"{sentiment.label} · {len(news.articles)} headlines",
                "tone": sentiment_tone,
            },
        ]
    )

    section_header(
        "Price action",
        f"Candles · MA{settings.ma_fast}/{settings.ma_mid}/{settings.ma_slow} · RSI · MACD",
    )
    try:
        fig = build_dashboard_chart(df, smc, settings, signal=active_signal)
        st.plotly_chart(
            fig,
            width="stretch",
            config={
                "displaylogo": False,
                "scrollZoom": True,
                "modeBarButtonsToRemove": ["lasso2d", "select2d"],
            },
        )
    except Exception as exc:
        st.error(f"Could not render chart: {exc}")

    lower_left, lower_right = st.columns([0.58, 0.42], gap="large")
    with lower_left:
        section_header("Active setup", "risk-defined · current candle")
        signal_panel(active_signal, active_outcome, settings, float(price))
        if active_signal:
            with st.expander("Copy trade ticket"):
                ticket = (
                    f"BTCUSDT {active_signal.side}\n"
                    f"Entry: {active_signal.entry:,.2f}\n"
                    f"Stop: {active_signal.stop_loss:,.2f}\n"
                    f"TP1: {active_signal.tp1:,.2f}\n"
                    f"TP2: {active_signal.tp2:,.2f}\n"
                    f"Risk: ${active_signal.risk_amount:,.0f}\n"
                    f"Qty: {active_signal.quantity:.6f} BTC"
                )
                st.code(ticket, language="text")
    with lower_right:
        section_header("News pulse", "optional NewsAPI feed")
        sentiment_gauge(sentiment)
        if news.articles:
            st.markdown("<div style='height:.55rem'></div>", unsafe_allow_html=True)
            news_cards(sentiment.articles, limit=3)
        else:
            st.markdown(
                '<div class="empty-state" style="margin-top:.55rem">Add a free NewsAPI key in '
                "Settings to bring live headlines and sentiment into the signal filter. "
                "Without news, technical signals still run with neutral sentiment.</div>",
                unsafe_allow_html=True,
            )

    section_header("Smart money map", "order blocks · liquidity · structure")
    left, right = st.columns([0.54, 0.46], gap="large")
    with left:
        _structure_snapshot(smc, settings, price)
    with right:
        _smc_table(smc, settings, price)
    with st.expander("Explain the current setup + SMC rules"):
        _explain_strategy(settings)


def _structure_snapshot(smc: SMCAnalysis, settings, price: float) -> None:
    last_bos = smc.last_bos
    last_sweep = smc.last_sweep
    support = f"${smc.nearest_support:,.0f}" if smc.nearest_support else "—"
    resistance = f"${smc.nearest_resistance:,.0f}" if smc.nearest_resistance else "—"
    bos_text = (
        f"{last_bos.direction.title()} @ ${last_bos.level:,.0f}"
        if last_bos
        else "No confirmed BOS"
    )
    sweep_text = (
        f"{last_sweep.direction.title()} @ ${last_sweep.level:,.0f}"
        if last_sweep
        else "No recent sweep"
    )
    metric_grid(
        [
            {
                "label": "Nearest support",
                "value": support,
                "sub": "Last confirmed swing low",
                "tone": "tone-green",
            },
            {
                "label": "Nearest resistance",
                "value": resistance,
                "sub": "Last confirmed swing high",
                "tone": "tone-red",
            },
            {
                "label": "Last BOS",
                "value": last_bos.direction.upper() if last_bos else "—",
                "sub": bos_text,
                "tone": "tone-cyan",
            },
            {
                "label": "Last sweep",
                "value": last_sweep.direction.upper() if last_sweep else "—",
                "sub": sweep_text,
                "tone": "tone-amber",
            },
        ]
    )
    active_obs = [zone for zone in smc.order_blocks if zone.active]
    st.caption(
        f"{len(active_obs)} active order block(s) · "
        f"{sum(1 for zone in smc.liquidity_pools if zone.active)} unswept liquidity pool(s) · "
        f"price ${price:,.0f}"
    )
    st.markdown(
        f'<div class="sd-rule">SMC confluence needs at least one primary event '
        f'(<code>order block</code>, <code>BOS</code> or <code>sweep</code>) plus a second '
        f'catalyst. Settings: swing {settings.swing_window}, displacement '
        f'{settings.displacement_atr:g}× ATR, liquidity tolerance '
        f'{settings.liquidity_tolerance_atr:g}× ATR.</div>',
        unsafe_allow_html=True,
    )


def _smc_table(smc: SMCAnalysis, settings, price: float) -> None:
    rows: list[dict[str, Any]] = []
    for zone in smc.order_blocks:
        if zone.active:
            rows.append(
                {
                    "Zone": "Order block",
                    "Bias": zone.direction.title(),
                    "Low": zone.bottom,
                    "High": zone.top,
                    "Touches": zone.touches,
                    "State": "Active",
                }
            )
    for pool in smc.liquidity_pools:
        if pool.active:
            rows.append(
                {
                    "Zone": "Liquidity",
                    "Bias": pool.direction.title(),
                    "Low": pool.bottom,
                    "High": pool.top,
                    "Touches": pool.meta.get("touch_count", pool.touches),
                    "State": "Unswept",
                }
            )
    if not rows:
        empty_state("No active order blocks or unswept liquidity pools right now.")
        return
    frame = pd.DataFrame(rows)
    frame["distance"] = ((frame["Low"] + frame["High"]) / 2 - price).abs()
    frame = frame.sort_values(["Zone", "distance"]).drop(columns=["distance"])
    st.markdown(
        '<div class="sd-rule" style="margin-bottom:.35rem">Yellow zones on the chart are '
        "order blocks; red dotted bands are liquidity pools. Showing the most relevant zones.</div>",
        unsafe_allow_html=True,
    )
    st.dataframe(
        frame.head(9),
        hide_index=True,
        width="stretch",
        height=245,
        column_config={
            "Low": st.column_config.NumberColumn("Low", format="$%.2f"),
            "High": st.column_config.NumberColumn("High", format="$%.2f"),
            "Touches": st.column_config.NumberColumn("Touches", format="%d"),
        },
    )


def _render_signals_tab(
    settings,
    history: list[Signal],
    outcomes: dict[str, SignalOutcome],
    db_error: str | None,
) -> None:
    section_header(
        "Signal journal",
        "backfilled causally · status is marked with conservative intrabar assumptions",
    )
    if db_error:
        st.warning(db_error, icon="🗄️")
    if not history:
        empty_state(
            "No signals yet. The scanner needs a MACD confirmation plus at least two SMC "
            "confluences before it logs a setup."
        )
        return

    rows = _signals_frame(history, outcomes)
    min_date = rows["_date"].min()
    max_date = rows["_date"].max()
    default_start = max(min_date, max_date - pd.DateOffset(days=89))
    f1, f2 = st.columns([0.58, 0.42])
    with f1:
        date_range = st.date_input(
            "Date range",
            value=(default_start.date(), max_date.date()),
            min_value=min_date.date(),
            max_value=max_date.date(),
        )
    with f2:
        min_conf = st.slider("Min confidence", 0, 100, 0, step=5)
    f3, f4, f5 = st.columns(3)
    with f3:
        side_filter = st.selectbox("Side", ["All", "BUY", "SELL"])
    with f4:
        status_filter = st.selectbox(
            "Status",
            ["All", "Open", "TP1", "TP2", "Stopped", "TP1 then SL", "Expired"],
        )
    with f5:
        sort_by = st.selectbox(
            "Sort by",
            ["Strongest first", "Latest first", "Highest confidence"],
            help="Strongest first ranks the filtered setups by confluence score.",
        )

    status_lookup = {
        "All": None,
        "Open": "OPEN",
        "TP1": "TP1",
        "TP2": "TP2",
        "Stopped": "SL",
        "TP1 then SL": "TP1→SL",
        "Expired": "EXPIRED",
    }
    filtered = rows.copy()
    if isinstance(date_range, tuple) and len(date_range) == 2:
        start_dt, end_dt = date_range
        filtered = filtered[
            (filtered["_date"] >= pd.Timestamp(start_dt, tz="UTC"))
            & (filtered["_date"] <= pd.Timestamp(end_dt, tz="UTC") + pd.DateOffset(days=1))
        ]
    if side_filter != "All":
        filtered = filtered[filtered["Side"] == side_filter]
    selected_status = status_lookup[status_filter]
    if selected_status:
        filtered = filtered[filtered["_status_short"] == selected_status]
    filtered = filtered[filtered["Confidence"] >= min_conf]
    if sort_by == "Strongest first":
        filtered = filtered.sort_values(
            ["Score", "Confidence", "_date"], ascending=[False, False, False]
        )
    elif sort_by == "Highest confidence":
        filtered = filtered.sort_values(["Confidence", "Score", "_date"], ascending=False)
    filtered = filtered.reset_index(drop=True)
    filtered_keys = set(filtered["_key"].tolist()) if not filtered.empty else set()
    filtered_signals = [signal for signal in history if signal.key in filtered_keys]

    tp2_count = int((filtered["_status_short"] == "TP2").sum())
    sl_count = int((filtered["_status_short"] == "SL").sum())
    avg_conf = float(filtered["Confidence"].mean()) if not filtered.empty else 0.0
    metric_grid(
        [
            {"label": "Setups", "value": str(len(filtered)), "sub": "filtered history"},
            {
                "label": "BUY",
                "value": str(int((filtered["Side"] == "BUY").sum())),
                "sub": "long setups",
                "tone": "tone-green",
            },
            {
                "label": "SELL",
                "value": str(int((filtered["Side"] == "SELL").sum())),
                "sub": "short setups",
                "tone": "tone-red",
            },
            {
                "label": "TP2 hit",
                "value": str(tp2_count),
                "sub": f"{sl_count} stopped out",
                "tone": "tone-green",
            },
            {
                "label": "Avg confidence",
                "value": f"{avg_conf:.0f}%",
                "sub": "signal confluence + news tilt",
                "tone": "tone-amber",
            },
        ]
    )

    section_header(
        "Trading signal rankings",
        f"{timeframe_label(settings.timeframe)} · strongest confluence first",
    )
    ranked_signals_panel(filtered_signals, outcomes, limit=5)

    section_header("History", f"{len(filtered)} rows · {sort_by.lower()}")
    display_columns = [
        "Date (UTC)",
        "Side",
        "Timeframe",
        "Entry",
        "Stop",
        "TP1",
        "TP2",
        "R:R",
        "Score",
        "Confidence",
        "Status",
        "Reasons",
    ]
    display = filtered[display_columns].copy()
    st.dataframe(
        display,
        hide_index=True,
        width="stretch",
        height=min(560, 90 + 34 * len(display)),
        column_config={
            "Entry": st.column_config.NumberColumn("Entry", format="$%.2f"),
            "Stop": st.column_config.NumberColumn("Stop", format="$%.2f"),
            "TP1": st.column_config.NumberColumn("TP1", format="$%.2f"),
            "TP2": st.column_config.NumberColumn("TP2", format="$%.2f"),
            "R:R": st.column_config.TextColumn("R:R", width="small"),
            "Score": st.column_config.NumberColumn("Score", format="%d", width="small"),
            "Confidence": st.column_config.ProgressColumn(
                "Confidence", min_value=0, max_value=100, format="%.0f%%"
            ),
            "Reasons": st.column_config.TextColumn("Reasons", width="large"),
        },
    )

    csv_bytes = build_signals_csv(filtered_signals, outcomes)
    left, right = st.columns([0.22, 0.78])
    with left:
        st.download_button(
            "⬇ Export CSV",
            data=csv_bytes,
            file_name=(
                f"btc-{timeframe_short(settings.timeframe).replace(' ', '')}-signals-"
                f"{datetime.now(timezone.utc).date().isoformat()}.csv"
            ),
            mime="text/csv",
            width="stretch",
        )
    with right:
        st.caption(
            "CSV includes rank, timeframe, score, confidence, R:R, news sentiment and "
            "confluence reasons. Persistence uses SQLite at data/signals.db."
        )

    if not filtered.empty:
        with st.expander("Inspect a signal"):
            options = {
                f"{row['Date (UTC)']} · {row['Side']} · {row['Status']}": row["_key"]
                for _, row in filtered.iterrows()
            }
            chosen = st.selectbox("Signal", list(options.keys()))
            chosen_signal = next(
                (signal for signal in history if signal.key == options[chosen]), None
            )
            if chosen_signal:
                _signal_detail(chosen_signal, outcomes.get(chosen_signal.key))


def _signals_frame(
    history: list[Signal], outcomes: dict[str, SignalOutcome]
) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for signal in history:
        outcome = outcomes.get(signal.key)
        date_value = pd.Timestamp(signal.bar_time)
        if date_value.tzinfo is None:
            date_value = date_value.tz_localize("UTC")
        rows.append(
            {
                "_date": date_value,
                "_status_short": outcome.status_short if outcome else "UNKNOWN",
                "_key": signal.key,
                "Date (UTC)": date_value.strftime(
                    "%d %b %Y %H:%M" if signal.timeframe not in {"1d", "1w"} else "%d %b %Y"
                ),
                "Side": signal.side,
                "Timeframe": signal.timeframe.upper(),
                "Entry": signal.entry,
                "Stop": signal.stop_loss,
                "TP1": signal.tp1,
                "TP2": signal.tp2,
                "R:R": f"1:{signal.rr_tp1:.1f} / 1:{signal.rr_tp2:.1f}",
                "Score": signal.score,
                "Confidence": signal.confidence,
                "Status": outcome.status if outcome else "Unknown",
                "News": f"{signal.sentiment_label} ({signal.sentiment:+.1f})"
                if signal.sentiment
                else "Neutral",
                "Qty": signal.quantity,
                "Notional": signal.notional,
                "Reasons": " · ".join(signal.reasons[:6]),
            }
        )
    frame = pd.DataFrame(rows)
    return frame.sort_values("_date", ascending=False).reset_index(drop=True)


def _signal_detail(signal: Signal, outcome: SignalOutcome | None) -> None:
    st.markdown(
        f"**{signal.side}** · entry **${signal.entry:,.2f}** · "
        f"SL **${signal.stop_loss:,.2f}** · TP1 **${signal.tp1:,.2f}** · "
        f"TP2 **${signal.tp2:,.2f}**"
    )
    st.caption(
        f"{signal.bar_time[:16].replace('T', ' ')} UTC · score {signal.score} · "
        f"confidence {signal.confidence:.0f}% · {signal.strength} · "
        f"size {signal.quantity:.6f} BTC (${signal.notional:,.0f} notional) · "
        f"news {signal.sentiment_label}"
    )
    if outcome:
        st.markdown(f"Outcome: **{outcome.status}** · held about {outcome.bars_held} bars.")
    for reason in signal.reasons:
        st.markdown(f"- {reason}")


def _render_news_tab(settings, news: NewsResult, sentiment: SentimentResult) -> None:
    section_header(
        "Bitcoin news pulse",
        f"last {NEWS_LOOKBACK_DAYS} days · optional NewsAPI free tier",
    )
    if news.status == "disabled":
        st.info(news.message, icon="🔑")
        left, right = st.columns(2)
        with left:
            st.markdown(
                """
#### Enable live sentiment
1. Create a free key at [newsapi.org](https://newsapi.org/register).
2. Paste it in **Settings → API keys**.
3. Press **Refresh data**.

The free tier allows 100 requests/month. This app caches news for 30 minutes
and requests at most one page of 30 headlines, so normal use stays well below the limit.
                """
            )
        with right:
            st.markdown(
                """
#### How sentiment is used
- Headlines are matched against weighted bullish and bearish keywords.
- Recency weighting gives the last 24 hours the most influence.
- The result is scored from **−5 to +5**.
- The latest signal gets a confidence tilt of up to ±20 points; strong
  opposing news caps confidence at 55%.
- News never fabricates a trade or hides the technical levels.
                """
            )
        st.markdown(
            '<div class="sd-rule">No key? The dashboard still works with neutral sentiment. '
            "Headlines are not scraped or invented.</div>",
            unsafe_allow_html=True,
        )
        return

    if news.status == "error":
        st.error(news.message, icon="📰")
        if st.button("Retry news fetch"):
            st.cache_data.clear()
            st.rerun()
        return

    top_left, top_right = st.columns([0.34, 0.66], gap="large")
    with top_left:
        sentiment_gauge(sentiment)
        st.caption(
            f"Fetched {news.fetched_at[:16].replace('T', ' ')} UTC · {news.message}"
        )
    with top_right:
        metric_grid(
            [
                {
                    "label": "Bullish headlines",
                    "value": str(sentiment.bullish_count),
                    "sub": "positive keyword weight",
                    "tone": "tone-green",
                },
                {
                    "label": "Bearish headlines",
                    "value": str(sentiment.bearish_count),
                    "sub": "negative keyword weight",
                    "tone": "tone-red",
                },
                {
                    "label": "Neutral headlines",
                    "value": str(sentiment.neutral_count),
                    "sub": "no strong keyword match",
                    "tone": "tone-muted",
                },
                {
                    "label": "Signal effect",
                    "value": f"{sentiment.score * 4:+.0f} pts",
                    "sub": "confidence tilt on latest setup",
                    "tone": "tone-amber",
                },
            ]
        )
        st.markdown(
            f'<div class="sd-rule" style="margin-top:.65rem">Current posture: '
            f'<b style="color:{sentiment_color(sentiment.score)}">{sentiment.label}</b>. '
            "A strong opposite-news reading reduces confidence but cannot create or erase "
            "the risk levels.</div>",
            unsafe_allow_html=True,
        )

    st.divider()
    f1, f2 = st.columns([0.3, 0.7])
    with f1:
        tone = st.selectbox("Sentiment filter", ["All", "Bullish", "Bearish", "Neutral"])
    with f2:
        query = st.text_input("Search headlines", placeholder="ETF, regulation, adoption…")
    articles = sentiment.articles
    if tone == "Bullish":
        articles = [item for item in articles if item.get("sentiment_label") == "Bullish"]
    elif tone == "Bearish":
        articles = [item for item in articles if item.get("sentiment_label") == "Bearish"]
    elif tone == "Neutral":
        articles = [item for item in articles if item.get("sentiment_label") == "Neutral"]
    if query.strip():
        needle = query.strip().lower()
        articles = [
            item
            for item in articles
            if needle in str(item.get("title", "")).lower()
            or needle in str(item.get("description", "")).lower()
        ]
    section_header("Headlines", f"{len(articles)} matching articles")
    news_cards(articles, limit=30)
    st.caption(
        "Sentiment is a keyword heuristic, not an LLM classification. Headlines remain "
        "untrusted third-party content; links open the original publisher."
    )


def _render_strategy_tab(settings, snapshot, quote) -> None:
    section_header(
        "Strategy controls",
        "saved to data/settings.json · applied to the next scan",
    )
    with st.form("strategy_form"):
        st.markdown("#### Indicators")
        c1, c2, c3, c4 = st.columns(4)
        with c1:
            rsi_period = st.number_input(
                "RSI period", 2, 50, settings.rsi_period, key="s_rsi_period"
            )
            rsi_oversold = st.number_input(
                "RSI oversold", 1.0, 49.0, settings.rsi_oversold, step=1.0, key="s_rsi_os"
            )
            rsi_overbought = st.number_input(
                "RSI overbought",
                51.0,
                99.0,
                settings.rsi_overbought,
                step=1.0,
                key="s_rsi_ob",
            )
        with c2:
            macd_fast = st.number_input(
                "MACD fast", 2, 50, settings.macd_fast, key="s_macd_fast"
            )
            macd_slow = st.number_input(
                "MACD slow", 5, 100, settings.macd_slow, key="s_macd_slow"
            )
            macd_signal = st.number_input(
                "MACD signal", 2, 50, settings.macd_signal, key="s_macd_sig"
            )
        with c3:
            ma_fast = st.number_input(
                "Fast MA", 2, 100, settings.ma_fast, key="s_ma_fast"
            )
            ma_mid = st.number_input(
                "Mid MA", 3, 200, settings.ma_mid, key="s_ma_mid"
            )
            ma_slow = st.number_input(
                "Slow MA", 5, 300, settings.ma_slow, key="s_ma_slow"
            )
        with c4:
            vwap_window = st.number_input(
                "VWAP window", 2, 200, settings.vwap_window, key="s_vwap"
            )
            atr_period = st.number_input(
                "ATR period", 2, 100, settings.atr_period, key="s_atr"
            )
            display_days = st.number_input(
                "Chart days", 30, 365, settings.display_days, key="s_days"
            )

        st.markdown("#### Smart money concepts")
        c1, c2, c3, c4 = st.columns(4)
        with c1:
            swing_window = st.number_input(
                "Swing confirmation", 1, 15, settings.swing_window, key="s_swing"
            )
            displacement_atr = st.number_input(
                "Displacement × ATR",
                0.3,
                5.0,
                settings.displacement_atr,
                step=0.1,
                key="s_disp",
            )
        with c2:
            ob_lookback_bars = st.number_input(
                "OB lookback bars", 2, 15, settings.ob_lookback_bars, key="s_ob"
            )
            liquidity_tolerance_atr = st.number_input(
                "Liquidity tolerance × ATR",
                0.02,
                2.0,
                settings.liquidity_tolerance_atr,
                step=0.05,
                key="s_liq",
            )
        with c3:
            equal_tolerance_atr = st.number_input(
                "Equal-level tolerance × ATR",
                0.01,
                0.8,
                settings.equal_tolerance_atr,
                step=0.01,
                key="s_eq",
            )
            fvg_min_atr = st.number_input(
                "Minimum FVG × ATR",
                0.01,
                2.0,
                settings.fvg_min_atr,
                step=0.05,
                key="s_fvg",
            )
        with c4:
            recent_bos_bars = st.number_input(
                "Recent BOS window", 1, 30, settings.recent_bos_bars, key="s_bos"
            )
            recent_sweep_bars = st.number_input(
                "Recent sweep window", 1, 15, settings.recent_sweep_bars, key="s_sweep"
            )

        st.markdown("#### Risk & signal gating")
        c1, c2, c3, c4, c5 = st.columns(5)
        with c1:
            sl_atr_mult = st.number_input(
                "SL × ATR", 0.2, 6.0, settings.sl_atr_mult, step=0.1, key="s_sl"
            )
        with c2:
            tp1_atr_mult = st.number_input(
                "TP1 × ATR", 0.3, 10.0, settings.tp1_atr_mult, step=0.1, key="s_tp1"
            )
        with c3:
            tp2_atr_mult = st.number_input(
                "TP2 × ATR", 0.4, 15.0, settings.tp2_atr_mult, step=0.1, key="s_tp2"
            )
        with c4:
            risk_amount = st.number_input(
                "Risk per trade ($)", 1.0, 1_000_000.0, settings.risk_amount, step=10.0, key="s_risk"
            )
        with c5:
            min_score = st.number_input(
                "Minimum score", 1, 20, settings.min_score, key="s_min"
            )
            cooldown_bars = st.number_input(
                "Cooldown bars", 0, 30, settings.cooldown_bars, key="s_cool"
            )

        st.markdown("#### Custom confluence rules")
        st.caption(
            "Optional. Each enabled rule adds its weight to the matching side's score when "
            "the field satisfies the operator against the threshold. Rules are evaluated "
            "with causal bar data and never execute code."
        )
        rule_columns = [
            "enabled",
            "name",
            "side",
            "field",
            "operator",
            "threshold",
            "weight",
        ]
        rules_frame = pd.DataFrame(settings.custom_rules, columns=rule_columns)
        if rules_frame.empty:
            rules_frame = pd.DataFrame(columns=rule_columns)
        edited_rules = st.data_editor(
            rules_frame,
            num_rows="dynamic",
            width="stretch",
            hide_index=True,
            key="strategy_rules_editor",
            column_config={
                "enabled": st.column_config.CheckboxColumn("On", default=True),
                "name": st.column_config.TextColumn("Rule name", width="medium"),
                "side": st.column_config.SelectboxColumn(
                    "Side", options=["both", "long", "short"], default="both"
                ),
                "field": st.column_config.SelectboxColumn(
                    "Field",
                    options=[
                        "rsi",
                        "macd_hist",
                        "close_vs_ma21_pct",
                        "close_vs_vwap_pct",
                        "volume_ratio",
                        "atr_pct",
                        "bos_recent",
                        "sweep_recent",
                        "ob_touch",
                        "fvg_active",
                    ],
                    default="rsi",
                ),
                "operator": st.column_config.SelectboxColumn(
                    "Operator", options=[">", "<", ">=", "<="], default=">"
                ),
                "threshold": st.column_config.NumberColumn(
                    "Threshold", step=0.1, format="%.2f"
                ),
                "weight": st.column_config.NumberColumn("Weight", min_value=0, max_value=5, step=1),
            },
        )

        st.markdown(
            f'<div class="sd-rule">Current risk geometry: a ${risk_amount:,.0f} risk with '
            f'a {sl_atr_mult:g}× ATR stop and {tp1_atr_mult:g}× / {tp2_atr_mult:g}× ATR targets '
            f'creates roughly 1:{tp1_atr_mult / sl_atr_mult:.1f} and '
            f'1:{tp2_atr_mult / sl_atr_mult:.1f} reward-to-risk.</div>',
            unsafe_allow_html=True,
        )
        submitted = st.form_submit_button("Save strategy", type="primary")

    if submitted:
        updates = {
            "rsi_period": rsi_period,
            "rsi_oversold": rsi_oversold,
            "rsi_overbought": rsi_overbought,
            "macd_fast": macd_fast,
            "macd_slow": macd_slow,
            "macd_signal": macd_signal,
            "ma_fast": ma_fast,
            "ma_mid": ma_mid,
            "ma_slow": ma_slow,
            "vwap_window": vwap_window,
            "atr_period": atr_period,
            "display_days": display_days,
            "swing_window": swing_window,
            "displacement_atr": displacement_atr,
            "ob_lookback_bars": ob_lookback_bars,
            "liquidity_tolerance_atr": liquidity_tolerance_atr,
            "equal_tolerance_atr": equal_tolerance_atr,
            "fvg_min_atr": fvg_min_atr,
            "recent_bos_bars": recent_bos_bars,
            "recent_sweep_bars": recent_sweep_bars,
            "sl_atr_mult": sl_atr_mult,
            "tp1_atr_mult": tp1_atr_mult,
            "tp2_atr_mult": tp2_atr_mult,
            "risk_amount": risk_amount,
            "min_score": min_score,
            "cooldown_bars": cooldown_bars,
            "custom_rules": _clean_rules(edited_rules),
        }
        updated = with_updates(settings, **updates)
        save_settings(updated)
        st.session_state.settings = updated
        st.session_state["seen_signal_keys"] = set()
        st.session_state["_reset_widgets"] = True
        st.toast("Strategy saved. The next scan uses the new parameters.", icon="✅")
        st.rerun()

    st.divider()
    section_header(
        "TradingView copy-paste",
        "generated with the settings above · Pine Script v5",
    )
    st.markdown(
        """
The overlay script mirrors the dashboard's MAs, VWAP, RSI/MACD scores, BOS,
sweeps and ATR risk levels. Add the RSI and MACD pane scripts separately if
you want the exact three-panel layout. Use the copy icon at the top-right of
each code block, or download the `.pine` file.
        """
    )
    scripts = pine_scripts(settings)
    script_tabs = st.tabs(list(scripts.keys()))
    for tab, (name, code) in zip(script_tabs, scripts.items()):
        with tab:
            safe_name = name.lower().replace(" + ", "-").replace(" ", "-")
            st.code(code, language="pine")
            st.download_button(
                "⬇ Download Pine script",
                data=code.encode("utf-8"),
                file_name=f"btc-{safe_name}.pine",
                mime="text/plain",
                key=f"pine_download_{safe_name}",
            )
    st.caption(
        "Backtest outputs are illustrative. Pine strategy fills, commissions and intrabar "
        "sequencing differ from this app's conservative evaluator."
    )
    _risk_preview(settings, snapshot, quote)


def _risk_preview(settings, snapshot, quote) -> None:
    atr = snapshot.get("atr")
    price = snapshot.get("close") or quote.price
    if not atr:
        return
    stop_distance = atr * settings.sl_atr_mult
    qty = settings.risk_amount / stop_distance if stop_distance else 0
    section_header("Live risk preview", f"BTC ${price:,.0f} · ATR ${atr:,.0f}")
    metric_grid(
        [
            {
                "label": "Long stop",
                "value": f"${price - stop_distance:,.0f}",
                "sub": f"{settings.sl_atr_mult:g}× ATR below spot",
                "tone": "tone-red",
            },
            {
                "label": "Long TP1 / TP2",
                "value": f"${price + atr * settings.tp1_atr_mult:,.0f} / ${price + atr * settings.tp2_atr_mult:,.0f}",
                "sub": f"{settings.tp1_atr_mult:g}× / {settings.tp2_atr_mult:g}× ATR",
                "tone": "tone-green",
            },
            {
                "label": "Position size",
                "value": f"{qty:.6f} BTC",
                "sub": f"${qty * price:,.0f} notional at spot",
                "tone": "tone-cyan",
            },
            {
                "label": "Risk / reward",
                "value": f"1:{settings.tp1_atr_mult / settings.sl_atr_mult:.1f} / 1:{settings.tp2_atr_mult / settings.sl_atr_mult:.1f}",
                "sub": f"${settings.risk_amount:,.0f} fixed risk",
                "tone": "tone-amber",
            },
        ]
    )


def _render_settings_tab(settings, news: NewsResult, history_count: int) -> None:
    section_header("Settings", "free data keys · refresh · app information")
    st.markdown("#### NewsAPI key")
    env_key = get_secret("NEWS_API_KEY")
    current_key = st.session_state.get("news_api_key", "")
    if current_key:
        masked = current_key[:4] + "…" + current_key[-4:] if len(current_key) > 8 else "set"
        st.success(
            f"NewsAPI key active for this session ({masked}). "
            f"News status: {news.status}.",
            icon="🔑",
        )
    else:
        st.info(
            "No NewsAPI key configured. Technical analysis and signals work normally; "
            "news sentiment stays neutral.",
            icon="📰",
        )
    st.text_input(
        "NewsAPI key",
        type="password",
        key="news_key_input",
        placeholder="Paste a newsapi.org key",
        help="Stored in the Streamlit session only. It is not written to settings.json.",
    )
    c1, c2, c3 = st.columns([0.26, 0.26, 0.48])
    with c1:
        if st.button("Use for this session", type="primary", width="stretch"):
            key = st.session_state.get("news_key_input", "").strip()
            st.session_state.news_api_key = key
            st.cache_data.clear()
            st.toast("NewsAPI key updated for this session.", icon="🔑")
            st.rerun()
    with c2:
        st.button(
            "Clear key",
            width="stretch",
            on_click=_clear_news_key,
        )
    with c3:
        st.caption(
            "For deployment, set `NEWS_API_KEY` in Streamlit secrets or the environment. "
            "The app sends one request and caches results for 30 minutes."
        )
        if env_key:
            st.caption("Environment / Streamlit secret key detected.")

    st.divider()
    st.markdown("#### Refresh & alerts")
    # Form widgets keep client-side state until submit, so incorporate the saved
    # values into their keys. A change made from the sidebar (or anywhere else)
    # then remounts the controls with the current settings.
    prefs_rev = (
        f"{int(settings.auto_refresh)}"
        f"_{settings.refresh_minutes}"
        f"_{int(settings.in_app_alerts)}"
    )
    with st.form("preferences_form"):
        c1, c2, c3 = st.columns(3)
        with c1:
            auto_refresh = st.toggle(
                "Auto-refresh app",
                value=settings.auto_refresh,
                key=f"set_auto_{prefs_rev}",
            )
        with c2:
            refresh_minutes = st.number_input(
                "Refresh interval (minutes)",
                5,
                120,
                settings.refresh_minutes,
                step=5,
                key=f"set_refresh_{prefs_rev}",
            )
        with c3:
            in_app_alerts = st.toggle(
                "In-app new-signal alerts",
                value=settings.in_app_alerts,
                key=f"set_alerts_{prefs_rev}",
            )
        st.caption(
            "The app refreshes market candles every 15 minutes and news every 30 minutes. "
            "External email/Discord notifications are intentionally not enabled in this MVP."
        )
        save_prefs = st.form_submit_button("Save preferences", type="primary")
    if save_prefs:
        updated = with_updates(
            settings,
            auto_refresh=auto_refresh,
            refresh_minutes=refresh_minutes,
            in_app_alerts=in_app_alerts,
        )
        save_settings(updated)
        st.session_state.settings = updated
        st.session_state["_auto_refresh_sync"] = bool(auto_refresh)
        st.toast("Preferences saved.", icon="✅")
        st.rerun()

    st.divider()
    left, right = st.columns(2, gap="large")
    with left:
        st.markdown("#### Data & storage")
        st.markdown(
            f"""
- **Candles:** Yahoo Finance public chart API, with CoinGecko fallback.
- **Spot quote:** CoinGecko simple price.
- **News:** NewsAPI free tier (optional).
- **Signal journal:** SQLite, `data/signals.db` · **{history_count}** rows loaded.
- **Strategy settings:** `data/settings.json` (no secrets).
- **Current version:** {APP_VERSION}
            """
        )
        st.caption(
            "On Streamlit Community Cloud the container filesystem is ephemeral; "
            "the SQLite journal resets when the app rebuilds. Local runs keep it."
        )
        st.download_button(
            "⬇ Download current settings",
            data=json.dumps(asdict(settings), indent=2).encode("utf-8"),
            file_name="signal-desk-settings.json",
            mime="application/json",
        )
    with right:
        st.markdown("#### Free API limits")
        st.markdown(
            """
| Provider | Use | Free limit |
|---|---|---|
| Yahoo Finance | Daily OHLCV | Public endpoint; be gentle |
| CoinGecko | Spot + fallback history | ~10 calls/min |
| NewsAPI | Headlines | 100 requests/month |

The app caches candles for 15 minutes, quotes for 5 minutes and news for 30
minutes. Normal single-user use is far below the limits.
            """
        )
        st.caption(
            "Yahoo Finance and CoinGecko are unofficial/public endpoints and can throttle. "
            "A production deployment should add a provider with an SLA."
        )

    st.divider()
    st.markdown("#### About this build")
    st.markdown(
        f"""
**{APP_NAME} v{APP_VERSION}** is a BTC-only first connected build. It includes the
full technical stack (RSI, MACD, MA7/21/50, VWAP, ATR, support/resistance), SMC
(order blocks, BOS, liquidity sweeps, equal highs/lows, FVG), ATR risk management,
a live analysis panel, a position-sizing calculator, ranked confluence setups,
signal journal, PDF/CSV export and TradingView Pine generators.

Charts, indicators, SMC and the signal journal switch together across **1m, 5m,
15m, 1h, 4h, 1D and 1W** using the sidebar timeframe selector.

The data layer is instrument-agnostic; the HDFC Bank (`HDFCBANK.BO`) adapter is
the next milestone on the architecture roadmap.
        """
    )
    _reset_button(settings, key="reset_settings", include_full=True)


def _reset_button(settings, key: str, include_full: bool = False) -> None:
    if not include_full:
        return
    st.divider()
    st.markdown("#### Danger zone")
    if st.button("Reset all strategy settings to defaults", key=key):
        defaults = reset_settings()
        save_settings(defaults)
        st.session_state.settings = defaults
        st.session_state["seen_signal_keys"] = set()
        st.session_state["_reset_widgets"] = True
        st.toast("All strategy settings reset to defaults.", icon="↺")
        st.rerun()


def _explain_strategy(settings) -> None:
    st.markdown(
        f"""
**Signal gate.** A BUY needs bullish MACD momentum, a score of at least
**{settings.min_score}**, at least two SMC catalysts and one primary catalyst
(order block touch, BOS or liquidity sweep). RSI must not be overbought. SELL is
the mirror image. The engine scans every completed **{timeframe_label(settings.timeframe)}**
candle in the selected timeframe and applies a **{settings.cooldown_bars}-bar**
cooldown per side.

**Confluence score.** RSI oversold/recovering, MACD histogram and momentum,
MA trend, VWAP side, order-block reaction, recent BOS, recent sweep and FVG
support each add points. Custom rules add their configured weight.

**Risk.** Entry is the signal candle close. Stop is **{settings.sl_atr_mult:g}× ATR**
away. TP1 and TP2 are **{settings.tp1_atr_mult:g}×** and
**{settings.tp2_atr_mult:g}× ATR** from entry. Quantity is fixed-risk:
`${settings.risk_amount:,.0f} / stop distance`.

**Causality.** Swing pivots become usable after confirmation, order blocks are
created at a break of structure, and FVGs are actionable on the next candle.
Historical outcomes are evaluated conservatively: if a stop and a target are
touched in the same candle, the stop is assumed first.

**News.** The latest setup's confidence is tilted by up to ±20 points based on
the weighted 7-day headline sentiment. Strong opposing news caps confidence at
55%; it does not change entry, stop or target levels.
    """
    )


def _clear_news_key() -> None:
    st.session_state.news_api_key = ""
    st.session_state.news_key_input = ""
    st.cache_data.clear()


def _clean_rules(frame: pd.DataFrame) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    if frame is None or frame.empty:
        return rules
    for record in frame.to_dict("records"):
        if not record.get("field"):
            continue
        try:
            threshold = float(record.get("threshold"))
            weight = int(record.get("weight"))
        except (TypeError, ValueError):
            continue
        if pd.isna(threshold) or pd.isna(weight):
            continue
        rules.append(
            {
                "enabled": bool(record.get("enabled", True)),
                "name": str(record.get("name") or record.get("field")),
                "side": str(record.get("side") or "both"),
                "field": str(record.get("field")),
                "operator": str(record.get("operator") or ">"),
                "threshold": threshold,
                "weight": max(0, min(weight, 5)),
            }
        )
    return rules[:20]


if __name__ == "__main__":
    main()
