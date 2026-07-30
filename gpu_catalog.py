"""Публичный каталог GPU-предложений.

Здесь нет «единого балла»: GPU-серверы сравниваются по сценарию, памяти,
модели оплаты и опубликованной цене. Значения обновляются только по
официальным страницам провайдеров.
"""

GPU_OFFERS = [
    {
        "provider": "VDSina",
        "slug": "vdsina",
        "title": "Стандартные серверы с GPU",
        "models": "NVIDIA L4 / NVIDIA L40S, дробная GPU-память",
        "vram_min": 2,
        "vram_max": 8,
        "price_month": 4770,
        "price_label": "от 4 770 ₽/мес.",
        "billing": "посуточная, от 159 ₽/день",
        "locations": "Россия и Нидерланды",
        "tasks": ("inference", "render"),
        "best_for": "Недорогой старт для инференса, AI-приложений и графики",
        "source": "https://vdsina.ru/plans-min-costs",
        "checked": "30.07.2026",
    },
    {
        "provider": "Selectel",
        "slug": "selectel",
        "title": "Cloud GPU",
        "models": "T4, A2, A30, A100, A2000, A5000, H100, H200, L4, RTX 4090",
        "vram_min": 6,
        "vram_max": 141,
        "price_month": 21999.36,
        "price_label": "от 21 999 ₽/мес.",
        "billing": "почасовая и помесячная",
        "locations": "Москва и другие российские пулы",
        "tasks": ("inference", "training", "render"),
        "best_for": "Гибкий облачный запуск, инференс, обучение и рендеринг",
        "source": "https://selectel.ru/services/cloud/servers/gpu/",
        "checked": "30.07.2026",
    },
    {
        "provider": "JustHost",
        "slug": "justhost",
        "title": "Dedicated GPU",
        "models": "NVIDIA T4, NVIDIA A16",
        "vram_min": 16,
        "vram_max": 64,
        "price_month": 33408,
        "price_label": "от 33 408 ₽/мес.",
        "billing": "месячная; цена от — при оплате за 12 месяцев",
        "locations": "Даллас, США",
        "tasks": ("inference", "training", "render"),
        "best_for": "Выделенная видеокарта, LLM, VDI и рабочая станция",
        "source": "https://justhost.ru/services/gpu/tariffs",
        "checked": "30.07.2026",
    },
    {
        "provider": "REG.RU",
        "slug": "reg-ru",
        "title": "Облачные серверы с GPU",
        "models": "NVIDIA A5000 24 ГБ, NVIDIA A100 80 ГБ",
        "vram_min": 24,
        "vram_max": 80,
        "price_month": None,
        "price_label": "цена в калькуляторе",
        "billing": "облачная",
        "locations": "Россия",
        "tasks": ("inference", "training", "render"),
        "best_for": "CUDA, машинное обучение, аналитика и 3D",
        "source": (
            "https://help.reg.ru/support/servery-vps/oblachnyye-servery/"
            "zakaz-i-upravleniye-uslugoy-oblachnyye-servery/"
            "oblachnye-servery-s-gpu"
        ),
        "checked": "30.07.2026",
    },
]
