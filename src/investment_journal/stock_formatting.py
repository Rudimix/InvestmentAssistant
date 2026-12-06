"""Карточки подбора с исходными периодами и явными пропусками оценок."""

from collections import Counter
from decimal import Decimal
import re
from urllib.parse import urlsplit

from .message_formatting import message_parts


MODES = {"fundamental": "Фундаментальный", "technical": "Технический", "combined": "Совместный"}
METRICS = {"pe": "P/E", "pb": "P/B", "ev_ebitda": "EV/EBITDA", "net_debt_to_ebitda": "Чистый долг / EBITDA",
           "revenue_growth": "Изменение выручки", "net_profit_growth": "Изменение прибыли"}
FEATURES = {"momentum_1m": "Моментум за месяц", "momentum_3m": "Моментум за 3 месяца", "momentum_12m": "Моментум за 12 месяцев",
            "sma50": "SMA 50", "sma200": "SMA 200", "sma_spread": "SMA 50 относительно SMA 200", "rsi14": "RSI 14",
            "volatility": "Дневная волатильность", "drawdown": "Просадка по истории", "relative_volume": "Относительный объём"}
SECTORS = {"financial": "Финансы", "energy": "Энергетика", "materials": "Материалы", "industrials": "Промышленность",
           "consumer": "Потребительский сектор", "it": "Информационные технологии", "telecom": "Телекоммуникации",
           "utilities": "Коммунальные услуги", "health_care": "Здравоохранение", "real_estate": "Недвижимость"}
FIELD_LABELS = {**METRICS, "net_profit": "чистая прибыль", "net_interest_income": "чистый процентный доход",
                "net_fee_income": "чистый комиссионный доход", "equity": "собственный капитал", "cash": "денежные средства",
                "loans": "кредиты", "assets": "активы", "revenue": "выручка", "total_debt": "совокупный долг"}


def readable_reason(text):
    text = text.replace("Страна риска бизнеса отличается от RUS", "Компания относится к бизнесу за пределами России по справочнику брокера")
    text = re.sub(r"\b(?:" + "|".join(sorted(FIELD_LABELS, key=len, reverse=True)) + r")\b",
                  lambda match: FIELD_LABELS[match[0]], text)
    text = text.replace("RUS", "Россия").replace("MCP-материалов", "материалов брокера")
    if re.search(r"[a-f0-9]{32,}|\b\w+_\w+\b", text):
        return "Часть исходных данных недоступна или требует уточнения"
    return text


def quality_lines(quality):
    lines = []
    extraction = False
    for reason in quality:
        if re.search(r"\bстраниц[аеуы]?\s+\d+", reason, re.IGNORECASE):
            extraction = True
        else:
            lines.append(readable_reason(reason))
    if extraction:
        lines.insert(0, "Финансовые показатели подтверждены частично. Исходные отчёты доступны по ссылкам ниже.")
    return list(dict.fromkeys(lines))


def source_lines(links):
    lines, seen = [], set()
    missing = False
    for link in links:
        url = link.get("url") or ""
        try:
            parsed = urlsplit(url)
        except ValueError:
            missing = True
            continue
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            missing = True
            continue
        if url in seen:
            continue
        seen.add(url)
        label = link.get("title") or link.get("source") or "Исходный документ"
        if link.get("period"):
            label += " · " + link["period"]
        lines.extend([label, url])
    if missing:
        lines.append("Для части материалов исходная ссылка отсутствует")
    return ["", "Источники", *lines] if lines else []


def candidate_title(candidate):
    entry = candidate["entry"]
    return f"{entry['ticker']} · сектор {SECTORS.get(entry['sector'], entry['sector']) or 'не подтверждён'}"


def number(value):
    return "недоступно" if value is None else f"{Decimal(str(value)):.2f}"


def candidate_lines(candidate, mode, include_sources=True):
    entry = candidate["entry"]
    score = candidate["score"]
    rank = f"{number(score)} из 100" if score is not None else "недоступен"
    lines = [candidate_title(candidate),
             f"Исходная цена {number(entry['price'])} {entry['currency'].upper()} · дата свечи {str(entry['price_at'])[:10]}",
             f"Отраслевой ранг · {rank}"]
    if mode != "technical":
        lines.extend(["", "Фундаментальный анализ"])
        fundamental = candidate["fundamental"]
        for name, metric in fundamental["metrics"].items():
            suffix = "%" if metric["unit"] == "percent" else ""
            lines.append(f"{METRICS[name]} — {number(metric['value'])}{suffix} · {metric['period_start']}–{metric['period_end']} · {metric['standard']} · {metric['currency'].upper()}")
            if metric.get("capitalization_scope") == "catalog_classes":
                lines.append("Основа мультипликатора · суммарная капитализация известных классов в проверенной выборке")
            peer = fundamental["comparisons"].get(name)
            if peer:
                lines.append(f"Медиана сопоставимых эмитентов {number(peer['median'])} · отклонение ниже медианы {number(peer['discount_percent'])}%")
                lines.append(f"Сопоставимых эмитентов — {len(peer['peer_ids'])}")
                if peer["potential_undervaluation"]:
                    lines.append("Мультипликатор ниже отраслевой медианы, есть признак потенциальной недооценённости")
        lines.extend(quality_lines(fundamental["reasons"]))
    if mode != "fundamental":
        lines.extend(["", "Технический анализ"])
        technical = candidate["technical"]
        for name, value in technical["features"].items():
            unit = entry["currency"].upper() if name in {"sma50", "sma200"} else "" if name in {"rsi14", "relative_volume"} else "%"
            lines.append(f"{FEATURES[name]} — {number(value)} {unit}".rstrip())
        lines.extend(quality_lines(technical["signals"]+technical["reasons"]))
    if mode == "combined":
        lines.append({"agree": "Отраслевые сигналы двух методов согласуются", "conflict": "Отраслевые сигналы двух методов противоречат друг другу",
                      "unavailable": "Для совместного ранга недостаточно обязательных данных"}[candidate["combined"]["agreement"]])
    suitability = candidate["suitability"]
    lines.extend(["", "Соответствие профилю"])
    lines.append({"conditional": "Личные лимиты для одного лота предварительно соблюдены", "restricted": "Есть конфликт с личными ограничениями или доступностью",
                  "unknown": "Личная пригодность требует дополнительных данных"}[suitability["status"]])
    lines.extend(quality_lines(suitability["reasons"]))
    for name, value in suitability["metrics"].items():
        label = {"one_lot_before_costs": "Один лот до комиссии", "cash_after_before_costs": "Остаток после одного лота до комиссии",
                 "position_after_pct": "Доля бумаги после одного лота", "sector_after_pct": "Доля сектора после одного лота"}[name]
        unit = "%" if name.endswith("pct") else entry["currency"].upper()
        lines.append(f"{label} — {number(value)} {unit}")
    forecast = candidate.get("forecast", {})
    lines.extend(["", "Прогноз роста"])
    if forecast.get("available"):
        record, card = forecast["forecast"], forecast["model_card"]
        lines.append(f"Прогноз на 12 месяцев · до {record['target_at']} · {record['currency'].upper()}")
        source = Decimal(record["source_price"])
        for name, label in (("low_price", "Неблагоприятный сценарий"), ("base_price", "Базовый сценарий"), ("high_price", "Благоприятный сценарий")):
            value = Decimal(record[name])
            lines.append(f"{label} — {number(value)} {record['currency'].upper()} · изменение {number((value/source-1)*100)}%")
        lines.extend(quality_lines(record["limitations"]))
        lines.append(f"Модель обучена на данных до {card['trained_until']}")
        validation = card["validation"]
        lines.append(f"Временная проверка базовой Ridge до коррекции смещения · {validation['count']} прогнозов · MAE логарифмической доходности {number(validation['mae_log'])}")
        lines.append(f"Сохранение цены · MAE {number(validation['persistence_mae_log'])} · смещение модели {number(validation['bias_log'])}")
    else:
        reason = forecast.get("reason", "проверенная модель недоступна")
        if "артефакт" in reason.lower():
            reason = "Модель для выбранного режима пока не подготовлена"
        lines.append("Прогноз на 12 месяцев · "+readable_reason(reason))
    if include_sources:
        links = candidate.get("source_links", []) + candidate.get("evidence", [])
        lines.extend(source_lines(links))
    return lines


def screening_parts(screening, universe, page=1):
    lines = [f"Подбор акций · {MODES[screening['mode']]} режим", f"Дата оценки {screening['as_of']}",
             "Критерий бизнеса · компании с российским бизнесом по справочнику брокера", f"Дата состава выборки {universe.as_of.isoformat()}",
             f"В каталоге {universe.catalog_count} записей · проверено {len(universe.entries)} бумаг · прошло {len(screening['candidates'])}",
             f"Профиль · {'подтверждён' if screening['profile_revision'] else 'отсутствует'}",
             "Ранги сравнивают бумаги одной отрасли с равными весами двух блоков в совместном режиме.",
             "Исторический состав каталога восстановлен частично."]
    policy = universe.inputs.get("policy", {})
    lines.append(f"Ликвидность · медиана за {policy.get('liquidity_days')} свечей от {policy.get('minimum_turnover_rub')} RUB в день, давность цены до {policy.get('maximum_price_age_days')} дней")
    candidates = screening["candidates"][(page-1)*10:page*10]
    lines.append(f"Страница {page} из {max(1, (len(screening['candidates'])+9)//10)}")
    for candidate in candidates:
        lines.append("")
        lines.extend(candidate_lines(candidate, screening["mode"], include_sources=False))
    if not screening["candidates"]:
        lines.append("Кандидаты по подтверждённым данным отсутствуют")
    excluded = Counter(reason for entry in universe.entries if not entry.included for reason in entry.reasons)
    if excluded:
        lines.append("Причины исключений из выборки")
        lines.extend(f"• {readable_reason(reason)} · {count}" for reason, count in excluded.most_common())
    if screening["quality"]:
        lines.extend(["", "Ограничения данных", *quality_lines(screening["quality"])])
    links = screening.get("source_links", [])
    if not links:
        links = [link for candidate in screening["candidates"] for link in candidate.get("source_links", []) + candidate.get("evidence", [])]
    lines.extend(source_lines(links))
    headings = [candidate_title(candidate) for candidate in candidates]
    return message_parts("\n".join(lines), headings=headings)
