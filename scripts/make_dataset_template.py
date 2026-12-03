"""Генерирует шаблон датасета для SFT (XLSX).

Запуск (нужен openpyxl):
    python scripts/make_dataset_template.py

Результат: docs/templates/dataset-template.xlsx
"""

from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "docs" / "templates" / "dataset-template.xlsx"

HEADERS = [
    ("id", 10, "Уникальный номер примера, например QA-0001"),
    ("question", 46, "Вопрос сотрудника так, как он его задаёт"),
    ("reference_answer", 60, "Эталонный ответ строго по документам, без домыслов"),
    ("bad_answer", 40, "Что ответила модель (если был неудачный ответ) — для анализа"),
    ("source_document", 30, "Название документа-источника"),
    ("source_version", 12, "Версия документа, например 3"),
    ("source_url", 34, "Ссылка на раздел wiki или путь к файлу"),
    ("category", 20, "Категория: отпуска, больничные, командировки…"),
    ("department", 16, "Подразделение: HR, Finance, IT…"),
    ("author", 18, "Кто подготовил пример"),
    ("status", 14, "draft | pending | approved | rejected"),
    ("notes", 34, "Комментарий ревьюера"),
]

SAMPLES = [
    ["QA-0001", "Сколько дней отпуска без сохранения зарплаты можно взять за год?",
     "До 14 календарных дней в году, если иное не предусмотрено трудовым законодательством.",
     "Модель ответила «28 дней», перепутав с ежегодным оплачиваемым отпуском.",
     "Положение об отпусках", "3", "wiki/hr/otpuska#chunk-4",
     "отпуска", "HR", "Иванова А.", "approved", "Проверено юристом"],
    ["QA-0002", "Как оформить командировку на один день?",
     "Оформляется приказом руководителя; суточные не выплачиваются, если поездка не требует ночёвки.",
     "", "Положение о командировках", "2", "wiki/hr/komandirovki#chunk-2",
     "командировки", "HR", "Петров И.", "pending", ""],
    ["QA-0003", "Где взять шаблон заявления на отпуск?",
     "Шаблон размещён в разделе «Кадры → Шаблоны документов», файл «Заявление на отпуск.docx».",
     "", "Регламент кадрового документооборота", "1", "wiki/hr/templates#chunk-1",
     "документы", "HR", "Сидорова М.", "draft", "Нужна проверка ссылки"],
]

STATUSES = '"draft,pending,approved,rejected"'


def main() -> int:
    book = Workbook()

    sheet = book.active
    sheet.title = "Примеры"
    header_fill = PatternFill("solid", fgColor="37352F")
    header_font = Font(color="FFFFFF", bold=True, size=11)

    for column, (name, width, _hint) in enumerate(HEADERS, start=1):
        cell = sheet.cell(row=1, column=column, value=name)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(vertical="center")
        sheet.column_dimensions[get_column_letter(column)].width = width

    for row_index, row in enumerate(SAMPLES, start=2):
        for column, value in enumerate(row, start=1):
            cell = sheet.cell(row=row_index, column=column, value=value)
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(HEADERS))}1"

    status_column = get_column_letter([name for name, _w, _h in HEADERS].index("status") + 1)
    validation = DataValidation(type="list", formula1=STATUSES, allow_blank=False)
    sheet.add_data_validation(validation)
    validation.add(f"{status_column}2:{status_column}5000")

    info = book.create_sheet("Инструкция", 0)
    info.column_dimensions["A"].width = 110
    lines = [
        ("Шаблон датасета для дообучения (SFT/QLoRA)", True),
        ("", False),
        ("1. Заполняйте лист «Примеры», не меняя порядок колонок.", False),
        ("2. Обязательные поля: id, question, reference_answer, source_document, source_version, status.", False),
        ("3. reference_answer — только факты из документа-источника. Без общих рассуждений.", False),
        ("4. bad_answer заполняйте, если есть неудачный ответ модели — это материал для улучшения.", False),
        ("5. status: draft → pending → approved (или rejected). В обучение попадут только approved.", False),
        ("6. Минимум для старта — 500 approved-примеров; целевое качество — 1000–2000.", False),
        ("7. Один вопрос — одна строка. Дубликаты удаляются автоматически при импорте.", False),
        ("8. Не вставляйте конфиденциальные персональные данные: имена клиентов, паспорта, суммы.", False),
        ("", False),
        ("Колонки:", True),
    ]
    for index, (text, bold) in enumerate(lines, start=1):
        cell = info.cell(row=index, column=1, value=text)
        cell.font = Font(bold=bold, size=12 if index == 1 else 11)
        cell.alignment = Alignment(wrap_text=True, vertical="top")

    row = len(lines) + 2
    for name, _width, hint in HEADERS:
        info.cell(row=row, column=1, value=f"{name} — {hint}").alignment = Alignment(wrap_text=True)
        info.cell(row=row, column=1).font = Font(size=10)
        row += 1

    TARGET.parent.mkdir(parents=True, exist_ok=True)
    book.save(TARGET)
    print(f"создан {TARGET}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
