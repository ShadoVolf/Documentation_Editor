"""Интеграционные тесты app/db.py на реальной СУБД (шаг 1.3).

Проверяются обёртки запросов, чтение кириллицы из столбцов cp1251,
часовой пояс сеанса и понятные сообщения при ошибках базы.
"""
from __future__ import annotations

import time
from datetime import datetime

import pytest
from sqlalchemy import text

from app import db as app_db


def test_wrappers_roundtrip(prepared_schema):
    """fetchall / fetchone / execute / execute_raw на реальной базе."""
    result = app_db.execute(
        "INSERT INTO `programs_type` (`Name`, `Note`) VALUES (:name, :note)",
        name="Редактор спецификаций",
        note="Чтение и правка",
    )
    assert result.lastrowid is not None
    assert result.rowcount == 1

    rows = app_db.fetchall(
        "SELECT `ID`, `Name` FROM `programs_type` WHERE `ID` = :id", id=result.lastrowid
    )
    assert len(rows) == 1
    assert rows[0]["Name"] == "Редактор спецификаций"

    row = app_db.fetchone(
        "SELECT `Name` FROM `programs_type` WHERE `ID` = :id", id=result.lastrowid
    )
    assert row == {"Name": "Редактор спецификаций"}
    assert app_db.fetchone("SELECT `Name` FROM `programs_type` WHERE `ID` = :id", id=-1) is None
    assert app_db.fetchall("SELECT `ID` FROM `programs_type` WHERE `ID` = :id", id=-1) == []

    updated = app_db.execute(
        "UPDATE `programs_type` SET `Note` = :note WHERE `ID` = :id",
        note="обновлено", id=result.lastrowid,
    )
    assert updated.rowcount == 1

    # execute_raw: DDL без параметров
    app_db.execute_raw("CREATE TABLE `__probe_wrappers` (`id` INT)")
    app_db.execute_raw("DROP TABLE `__probe_wrappers`")


def test_cyrillic_through_cp1251_column(prepared_schema):
    """Кириллица записывается в столбец cp1251 и читается без искажений."""
    normalized = "Добавлен быстрый режим расчёта -> кнопка «Быстро»"
    result = app_db.execute(
        "INSERT INTO `programs_changes` (`ProgramID`, `Text`, `Date`) "
        "VALUES (:pid, :text, NOW())",
        pid=1, text=normalized,
    )
    row = app_db.fetchone(
        "SELECT `Text` FROM `programs_changes` WHERE `ID` = :id", id=result.lastrowid
    )
    assert row["Text"] == normalized
    row["Text"].encode("cp1251")  # кодируется без ошибок


def test_empty_text_and_null_date_are_read(prepared_schema):
    """Записи с пустым текстом и датой читаются (план, 2.2.4)."""
    result = app_db.execute(
        "INSERT INTO `programs_changes` (`ProgramID`, `Text`) VALUES (:pid, NULL)",
        pid=2,
    )
    row = app_db.fetchone(
        "SELECT `Text`, `Date` FROM `programs_changes` WHERE `ID` = :id", id=result.lastrowid
    )
    assert row["Text"] is None
    assert row["Date"] is None  # без DEFAULT CURRENT_TIMESTAMP дата не заполняется


def test_update_overwrites_date_without_explicit_assignment(prepared_schema):
    """ON UPDATE CURRENT_TIMESTAMP перезаписывает Date при правке текста."""
    from tests.conftest import seed_changes

    engine = prepared_schema
    change_id = seed_changes(engine, 3, ["первая запись"])[0]
    before = app_db.fetchone(
        "SELECT `Date` FROM `programs_changes` WHERE `ID` = :id", id=change_id
    )["Date"]
    assert before is not None

    time.sleep(1.2)  # TIMESTAMP хранится с точностью до секунды
    app_db.execute(
        "UPDATE `programs_changes` SET `Text` = :text WHERE `ID` = :id",
        text="вторая запись", id=change_id,
    )
    after = app_db.fetchone(
        "SELECT `Date` FROM `programs_changes` WHERE `ID` = :id", id=change_id
    )["Date"]
    assert after is not None
    assert after != before  # дата перезаписана — поэтому при правке пишут Date = Date


def test_timestamp_respects_configured_time_zone(prepared_schema):
    """Часовой пояс сеанса берётся из конфигурации."""
    from tests.conftest import make_test_config

    cfg = make_test_config(db_time_zone="+03:00")
    app_db.reset_engine(cfg)
    try:
        row = app_db.fetchone("SELECT @@session.time_zone AS tz, NOW() AS now")
        assert row["tz"] == "+03:00"
        assert isinstance(row["now"], datetime)
    finally:
        app_db.reset_engine(make_test_config())


def test_execute_error_translated_to_russian(prepared_schema):
    """Ошибка базы в обёртке даёт понятное сообщение, а не трассировку."""
    with pytest.raises(app_db.DatabaseError) as exc_info:
        app_db.fetchall("SELECT `NoSuchColumn` FROM `programs_type`")
    assert "Столбец не найден" in str(exc_info.value)


def test_check_connection(prepared_schema):
    state = app_db.check_connection()
    assert state is not None
    assert state["server_version"]


def test_programs_type_required_columns(prepared_schema):
    """Обязательные столбцы существующих таблиц на месте."""
    with prepared_schema.connect() as conn:
        columns = {row["Field"] for row in conn.execute(text("SHOW COLUMNS FROM `programs_changes`")).mappings()}
    assert {"ID", "ProgramID", "Text", "Date"} <= columns
