"""Fill the catalogue with a demo assortment: categories, brands, products, photos, stock.

Stock arrives the way real stock does, one receipt at a time through
inventory.services.record_movement (ADR 0003). Demo data that reached the counters by
any other route would stop being evidence that the route the shop uses works.

The assortment is a fixed table, so a run is reproducible and `--purge` knows exactly
which rows it put there. `--count` takes a prefix of a deterministically shuffled order,
which is why a smaller run is still spread across every category.
"""

import random
import textwrap
import time
from dataclasses import dataclass
from decimal import Decimal
from io import BytesIO
from typing import Any

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils.text import slugify
from django.utils.translation import override
from PIL import Image, ImageDraw, ImageFont

from catalog.models import Brand, Category, Product, ProductImage, ProductVariant
from inventory.models import MovementKind, StockMovement
from inventory.services import record_movement

# Language code to text. Every catalogue string below carries all three (ADR 0005).
Text = dict[str, str]

DEFAULT_PRODUCT_COUNT = 200

# Fixed so that two runs of the same count seed the same products. Any product's own
# prices, variants, colours and stock are drawn from a generator seeded by its slug
# instead, so what a product looks like does not depend on how many were asked for.
ORDER_SEED = 20260829

# One product in this many is left with Ukrainian only, so that the fallback the rest of
# the shop relies on has something to fall back from.
UKRAINIAN_ONLY_EVERY = 11


@dataclass(frozen=True)
class CategorySpec:
    slug: str
    names: Text
    children: tuple["CategorySpec", ...] = ()


@dataclass(frozen=True)
class VariantSpec:
    """One of the forms a product is sold in: a spool size, a diameter, a hook number."""

    code: str
    names: Text
    attributes: dict[str, Any]


@dataclass(frozen=True)
class LeafSpec:
    """Everything the products of one category have in common.

    `noun` is the type word that opens a product name -- the only translated part of it,
    since a manufacturer and a model designation read the same in all three languages.
    """

    noun: Text
    description: Text
    price_band: tuple[int, int]
    variants: tuple[VariantSpec, ...]
    lines: tuple[tuple[str, str], ...]
    # False where the variants are not a size: a reel does not cost more because the
    # handle is on the left.
    price_varies_by_variant: bool = True


CATEGORY_TREE: tuple[CategorySpec, ...] = (
    CategorySpec(
        "spinning-fishing",
        {"uk": "Спінінгова ловля", "ru": "Спиннинговая ловля", "en": "Spinning fishing"},
        (
            CategorySpec(
                "reels",
                {"uk": "Котушки", "ru": "Катушки", "en": "Reels"},
                (
                    CategorySpec(
                        "spinning-reels",
                        {
                            "uk": "Безінерційні котушки",
                            "ru": "Безынерционные катушки",
                            "en": "Spinning reels",
                        },
                    ),
                    CategorySpec(
                        "baitcasting-reels",
                        {
                            "uk": "Мультиплікаторні котушки",
                            "ru": "Мультипликаторные катушки",
                            "en": "Baitcasting reels",
                        },
                    ),
                ),
            ),
            CategorySpec(
                "spinning-rods",
                {"uk": "Спінінгові вудлища", "ru": "Спиннинговые удилища", "en": "Spinning rods"},
            ),
            CategorySpec(
                "lures",
                {"uk": "Приманки", "ru": "Приманки", "en": "Lures"},
                (
                    CategorySpec(
                        "crankbaits",
                        {"uk": "Воблери", "ru": "Воблеры", "en": "Crankbaits"},
                    ),
                    CategorySpec(
                        "spoons",
                        {"uk": "Блешні", "ru": "Блёсны", "en": "Spoons and spinners"},
                    ),
                    CategorySpec(
                        "soft-baits",
                        {
                            "uk": "Силіконові приманки",
                            "ru": "Силиконовые приманки",
                            "en": "Soft baits",
                        },
                    ),
                ),
            ),
        ),
    ),
    CategorySpec(
        "feeder-and-float",
        {"uk": "Фідер і поплавок", "ru": "Фидер и поплавок", "en": "Feeder and float"},
        (
            CategorySpec(
                "feeder-rods",
                {"uk": "Фідерні вудлища", "ru": "Фидерные удилища", "en": "Feeder rods"},
            ),
            CategorySpec(
                "float-rods",
                {"uk": "Поплавцеві вудлища", "ru": "Поплавочные удилища", "en": "Float rods"},
            ),
        ),
    ),
    CategorySpec(
        "lines",
        {"uk": "Волосіні та шнури", "ru": "Лески и шнуры", "en": "Lines and braids"},
        (
            CategorySpec(
                "mono-lines",
                {
                    "uk": "Монофільні волосіні",
                    "ru": "Монофильные лески",
                    "en": "Monofilament lines",
                },
            ),
            CategorySpec(
                "braided-lines",
                {"uk": "Плетені шнури", "ru": "Плетёные шнуры", "en": "Braided lines"},
            ),
            CategorySpec(
                "fluorocarbon",
                {"uk": "Флюорокарбон", "ru": "Флюорокарбон", "en": "Fluorocarbon"},
            ),
        ),
    ),
    CategorySpec(
        "hooks",
        {"uk": "Гачки", "ru": "Крючки", "en": "Hooks"},
        (
            CategorySpec(
                "single-hooks",
                {"uk": "Одинарні гачки", "ru": "Одинарные крючки", "en": "Single hooks"},
            ),
            CategorySpec(
                "treble-hooks",
                {"uk": "Трійники", "ru": "Тройники", "en": "Treble hooks"},
            ),
        ),
    ),
    CategorySpec(
        "accessories",
        {"uk": "Аксесуари", "ru": "Аксессуары", "en": "Accessories"},
        (
            CategorySpec(
                "tackle-boxes",
                {"uk": "Коробки та ящики", "ru": "Коробки и ящики", "en": "Tackle boxes"},
            ),
            CategorySpec(
                "landing-nets",
                {"uk": "Підсаки", "ru": "Подсачеки", "en": "Landing nets"},
            ),
            CategorySpec(
                "tools",
                {"uk": "Інструменти", "ru": "Инструменты", "en": "Tools"},
            ),
        ),
    ),
)


def _sizes(*sizes: int) -> tuple[VariantSpec, ...]:
    """Reel spool sizes, where the designation is the same word in every language."""
    gear_ratios = {1000: "5.0:1", 2000: "5.0:1", 2500: "5.3:1", 3000: "5.8:1", 4000: "5.8:1"}
    return tuple(
        VariantSpec(
            code=str(size),
            names={language: str(size) for language in ("uk", "ru", "en")},
            attributes={
                "spool_size": size,
                "gear_ratio": gear_ratios.get(size, "6.2:1"),
                "bearings": 4 + size // 1000,
                "max_drag_kg": round(3.0 + size / 1000, 1),
            },
        )
        for size in sizes
    )


def _rods(*rods: tuple[str, str, int, str]) -> tuple[VariantSpec, ...]:
    """Rod lengths with the casting weight they are rated for."""
    return tuple(
        VariantSpec(
            code=f"{length.replace('.', '')}-{casting.replace('-', '')}",
            names={
                "uk": f"{length} м, {casting} г",
                "ru": f"{length} м, {casting} г",
                "en": f"{length} m, {casting} g",
            },
            attributes={
                "length_m": float(length),
                "casting_weight_g": casting,
                "sections": sections,
                "action": action,
            },
        )
        for length, casting, sections, action in rods
    )


def _lines(*specs: tuple[str, int, str]) -> tuple[VariantSpec, ...]:
    return tuple(
        VariantSpec(
            code=f"{diameter.replace('.', '')}-{metres}",
            names={
                "uk": f"{diameter} мм, {metres} м",
                "ru": f"{diameter} мм, {metres} м",
                "en": f"{diameter} mm, {metres} m",
            },
            attributes={
                "diameter_mm": float(diameter),
                "spool_length_m": metres,
                "breaking_strength_kg": float(strength),
            },
        )
        for diameter, metres, strength in specs
    )


def _hooks(*specs: tuple[int, int]) -> tuple[VariantSpec, ...]:
    return tuple(
        VariantSpec(
            code=f"n{number}-{pieces}",
            names={
                "uk": f"№ {number}, {pieces} шт",
                "ru": f"№ {number}, {pieces} шт",
                "en": f"size {number}, {pieces} pcs",
            },
            attributes={"hook_size": number, "pieces": pieces, "coating": "black nickel"},
        )
        for number, pieces in specs
    )


LEAVES: dict[str, LeafSpec] = {
    "spinning-reels": LeafSpec(
        noun={"uk": "Котушка", "ru": "Катушка", "en": "spinning reel"},
        description={
            "uk": (
                "Безінерційна котушка {brand} {series} з переднім фрикціоном, композитним "
                "ротором і запасною шпулею. Рівна укладка шнура під джиг, твічинг і ловлю "
                "на блешню."
            ),
            "ru": (
                "Безынерционная катушка {brand} {series} с передним фрикционом, композитным "
                "ротором и запасной шпулей. Ровная укладка шнура для джига, твичинга и ловли "
                "на блесну."
            ),
            "en": (
                "The {brand} {series} spinning reel carries a front drag, a composite rotor "
                "and a spare spool. An even line lay for jigging, twitching and spoon "
                "fishing."
            ),
        },
        price_band=(900, 7800),
        variants=_sizes(1000, 2000, 2500, 3000, 4000, 5000),
        lines=(
            ("Shimano", "Stradic FL"),
            ("Shimano", "Vanford"),
            ("Shimano", "Twin Power FD"),
            ("Shimano", "Sahara FJ"),
            ("Shimano", "Nasci FC"),
            ("Shimano", "Ultegra FC"),
            ("Shimano", "Sedona FJ"),
            ("Shimano", "Miravel"),
            ("Daiwa", "Ninja LT"),
            ("Daiwa", "Legalis LT"),
            ("Daiwa", "Revros LT"),
            ("Daiwa", "Exceler LT"),
            ("Daiwa", "Fuego LT"),
            ("Daiwa", "Caldia LT"),
            ("Daiwa", "Certate LT"),
            ("Daiwa", "BG LT"),
            ("Okuma", "Ceymar"),
            ("Okuma", "Custom Black"),
            ("Okuma", "Epixor XT"),
            ("Okuma", "Inspira"),
            ("Penn", "Battle III"),
            ("Penn", "Spinfisher VI"),
            ("Abu Garcia", "Cardinal SX"),
            ("Abu Garcia", "Revo SX"),
        ),
    ),
    "baitcasting-reels": LeafSpec(
        noun={
            "uk": "Мультиплікаторна котушка",
            "ru": "Мультипликаторная катушка",
            "en": "baitcasting reel",
        },
        description={
            "uk": (
                "Мультиплікаторна котушка {brand} {series} з магнітним гальмом шпулі та "
                "литою алюмінієвою рамою. Для важких приманок і силового вивільнення риби "
                "з трави."
            ),
            "ru": (
                "Мультипликаторная катушка {brand} {series} с магнитным тормозом шпули и "
                "литой алюминиевой рамой. Для тяжёлых приманок и силового вываживания из "
                "травы."
            ),
            "en": (
                "The {brand} {series} baitcaster runs a magnetic spool brake in a cast "
                "aluminium frame. Built for heavy lures and for pulling fish out of weed."
            ),
        },
        price_band=(2200, 11000),
        variants=(
            VariantSpec(
                code="rh",
                names={
                    "uk": "Права ручка",
                    "ru": "Правая ручка",
                    "en": "Right-hand retrieve",
                },
                attributes={
                    "retrieve": "right",
                    "gear_ratio": "7.1:1",
                    "bearings": 8,
                    "max_drag_kg": 5.0,
                },
            ),
            VariantSpec(
                code="lh",
                names={
                    "uk": "Ліва ручка",
                    "ru": "Левая ручка",
                    "en": "Left-hand retrieve",
                },
                attributes={
                    "retrieve": "left",
                    "gear_ratio": "7.1:1",
                    "bearings": 8,
                    "max_drag_kg": 5.0,
                },
            ),
        ),
        lines=(
            ("Shimano", "Curado DC"),
            ("Shimano", "SLX MGL"),
            ("Shimano", "Caius"),
            ("Abu Garcia", "Revo X"),
            ("Abu Garcia", "Ambassadeur C3"),
            ("Abu Garcia", "Max Pro"),
            ("Abu Garcia", "Black Max"),
            ("Daiwa", "Tatula CT"),
            ("Daiwa", "Fuego CT"),
            ("Daiwa", "Zillion SV"),
            ("Okuma", "Citrix"),
            ("Okuma", "Komodo SS"),
        ),
        price_varies_by_variant=False,
    ),
    "spinning-rods": LeafSpec(
        noun={"uk": "Спінінг", "ru": "Спиннинг", "en": "spinning rod"},
        description={
            "uk": (
                "Спінінгове вудлище {brand} {series} з вуглецевим бланком і рознесеною "
                "рукояттю. Чутлива вершинка передає найлегший тичок, запас потужності "
                "тримає трофей."
            ),
            "ru": (
                "Спиннинговое удилище {brand} {series} с углепластиковым бланком и "
                "разнесённой рукоятью. Чувствительная вершинка передаёт лёгкий тычок, "
                "запас мощности держит трофей."
            ),
            "en": (
                "The {brand} {series} spinning rod pairs a carbon blank with a split grip. "
                "A tip light enough for the smallest tap and a butt with power in reserve."
            ),
        },
        price_band=(700, 6500),
        variants=_rods(
            ("1.98", "3-14", 2, "fast"),
            ("2.13", "5-21", 2, "fast"),
            ("2.40", "7-28", 2, "fast"),
            ("2.70", "10-35", 2, "medium-fast"),
            ("3.00", "15-45", 2, "medium"),
        ),
        lines=(
            ("Shimano", "Catana FX"),
            ("Shimano", "Aernos AX"),
            ("Shimano", "Yasei Red"),
            ("Shimano", "Zodias"),
            ("Shimano", "Vengeance CX"),
            ("Daiwa", "Ninja X"),
            ("Daiwa", "Crossfire"),
            ("Daiwa", "Prorex XR"),
            ("Daiwa", "Exceler"),
            ("Daiwa", "Legalis"),
            ("Okuma", "Guide Select"),
            ("Okuma", "Light Range Fishing"),
            ("Okuma", "Altera"),
            ("Abu Garcia", "Vendetta"),
            ("Abu Garcia", "Devil Spin"),
            ("Savage Gear", "Bushwhacker XLNT"),
            ("Savage Gear", "SG2 Medium Game"),
            ("Kosadaka", "Blaze"),
            ("Kosadaka", "Intra"),
            ("Flagman", "Blackfire"),
        ),
    ),
    "feeder-rods": LeafSpec(
        noun={"uk": "Фідерне вудлище", "ru": "Фидерное удилище", "en": "feeder rod"},
        description={
            "uk": (
                "Фідерне вудлище {brand} {series} з трьома змінними квівертипами та "
                "подовженою рукояттю. Тримає годівницю на течії і не глушить поклівку "
                "ліща."
            ),
            "ru": (
                "Фидерное удилище {brand} {series} с тремя сменными квивертипами и "
                "удлинённой рукоятью. Держит кормушку на течении и не глушит поклёвку "
                "леща."
            ),
            "en": (
                "The {brand} {series} feeder rod comes with three quiver tips and a long "
                "handle. It holds a feeder in current without deadening a bream bite."
            ),
        },
        price_band=(900, 5200),
        variants=tuple(
            VariantSpec(
                code=code,
                names={
                    "uk": f"{length} м, до {test} г",
                    "ru": f"{length} м, до {test} г",
                    "en": f"{length} m, up to {test} g",
                },
                attributes={
                    "length_m": float(length),
                    "test_curve_g": test,
                    "sections": 3,
                    "quiver_tips": 3,
                },
            )
            for code, length, test in (
                ("330-90", "3.30", 90),
                ("360-120", "3.60", 120),
                ("390-150", "3.90", 150),
                ("420-180", "4.20", 180),
            )
        ),
        lines=(
            ("Shimano", "Aero X7 Distance Feeder"),
            ("Shimano", "Beastmaster CX Feeder"),
            ("Shimano", "Alivio CX Feeder"),
            ("Daiwa", "Ninja Feeder"),
            ("Daiwa", "Black Widow Feeder"),
            ("Daiwa", "Windcast Feeder"),
            ("Flagman", "Sherman Pro Feeder"),
            ("Flagman", "Magnum Feeder"),
            ("Flagman", "Armadale Feeder"),
            ("Carp Zoom", "Method Feeder"),
            ("Brain", "Apex Feeder"),
            ("Okuma", "Custom Black Feeder"),
        ),
    ),
    "float-rods": LeafSpec(
        noun={"uk": "Поплавцеве вудлище", "ru": "Поплавочное удилище", "en": "float rod"},
        description={
            "uk": (
                "Поплавцеве вудлище {brand} {series} телескопічної будови, легке в руці "
                "навіть на довгій проводці. Стандартний варіант для берегової ловлі "
                "мирної риби."
            ),
            "ru": (
                "Поплавочное удилище {brand} {series} телескопической конструкции, лёгкое "
                "в руке даже на долгой проводке. Стандартный вариант для береговой ловли "
                "мирной рыбы."
            ),
            "en": (
                "The {brand} {series} telescopic float rod stays light in the hand through "
                "a long trot. The default choice for bank fishing for silver fish."
            ),
        },
        price_band=(400, 2600),
        variants=tuple(
            VariantSpec(
                code=str(int(float(length) * 100)),
                names={
                    "uk": f"{length} м",
                    "ru": f"{length} м",
                    "en": f"{length} m",
                },
                attributes={"length_m": float(length), "sections": sections, "rings": rings},
            )
            for length, sections, rings in (
                ("4.00", 4, 0),
                ("5.00", 5, 0),
                ("6.00", 6, 6),
                ("7.00", 7, 7),
            )
        ),
        lines=(
            ("Shimano", "Catana CX Telefloat"),
            ("Shimano", "Alivio CX TE Float"),
            ("Daiwa", "Ninja Tele Pole"),
            ("Daiwa", "Crossfire Bolo"),
            ("Flagman", "Tregaron Match"),
            ("Flagman", "Sensor Bolognese"),
            ("Brain", "Classic Pole"),
            ("Carp Zoom", "Match Master"),
        ),
    ),
    "crankbaits": LeafSpec(
        noun={"uk": "Воблер", "ru": "Воблер", "en": "crankbait"},
        description={
            "uk": (
                "Воблер {brand} {series} з власною грою на рівномірній проводці та на "
                "твічингу. Заводські гачки і система дальнього закиду з переміщенням "
                "вантажу."
            ),
            "ru": (
                "Воблер {brand} {series} с собственной игрой на равномерной проводке и на "
                "твичинге. Заводские крючки и система дальнего заброса с перемещением "
                "груза."
            ),
            "en": (
                "The {brand} {series} crankbait works on a straight retrieve and on the "
                "twitch alike. Factory trebles and a weight transfer system for distance."
            ),
        },
        price_band=(120, 620),
        variants=tuple(
            VariantSpec(
                code=f"{length}mm",
                names={
                    "uk": f"{length} мм, {weight} г",
                    "ru": f"{length} мм, {weight} г",
                    "en": f"{length} mm, {weight} g",
                },
                attributes={
                    "length_mm": length,
                    "weight_g": weight,
                    "diving_depth_m": depth,
                },
            )
            for length, weight, depth in (
                (50, 4.0, 0.8),
                (70, 8.5, 1.5),
                (90, 11.0, 2.5),
                (110, 14.0, 3.0),
                (130, 25.0, 4.5),
            )
        ),
        lines=(
            ("Rapala", "Original Floater"),
            ("Rapala", "X-Rap"),
            ("Rapala", "Shad Rap"),
            ("Rapala", "Countdown"),
            ("Rapala", "Husky Jerk"),
            ("Rapala", "Jointed"),
            ("Rapala", "Team Esko"),
            ("Rapala", "BX Minnow"),
            ("Yo-Zuri", "3DB Minnow"),
            ("Yo-Zuri", "Crystal Minnow"),
            ("Yo-Zuri", "L-Minnow"),
            ("Yo-Zuri", "Pins Minnow"),
            ("Salmo", "Hornet"),
            ("Salmo", "Perch"),
            ("Salmo", "Slider"),
            ("Salmo", "Rattlin Hornet"),
            ("Salmo", "Executor"),
            ("Savage Gear", "4Play Herring"),
            ("Savage Gear", "Gravity Runner"),
            ("Kosadaka", "Ion XS"),
            ("Kosadaka", "Beta"),
            ("Daiwa", "Tournament Minnow"),
        ),
    ),
    "spoons": LeafSpec(
        noun={"uk": "Блешня", "ru": "Блесна", "en": "spoon"},
        description={
            "uk": (
                "Блешня {brand} {series} заводиться з першого оберту рукоятки і тримає гру "
                "на повільній проводці. Класика для щуки, окуня та голавля на малій річці."
            ),
            "ru": (
                "Блесна {brand} {series} заводится с первого оборота рукояти и держит игру "
                "на медленной проводке. Классика для щуки, окуня и голавля на малой реке."
            ),
            "en": (
                "The {brand} {series} spoon starts on the first turn of the handle and "
                "keeps working on a slow retrieve. A classic for pike, perch and chub."
            ),
        },
        price_band=(70, 380),
        variants=tuple(
            VariantSpec(
                code=f"n{number}",
                names={
                    "uk": f"№ {number}, {weight} г",
                    "ru": f"№ {number}, {weight} г",
                    "en": f"size {number}, {weight} g",
                },
                attributes={"spoon_size": number, "weight_g": weight, "finish": finish},
            )
            for number, weight, finish in (
                (1, 3.5, "silver"),
                (2, 4.5, "silver"),
                (3, 6.5, "gold"),
                (4, 9.0, "copper"),
                (5, 13.0, "silver"),
            )
        ),
        lines=(
            ("Mepps", "Aglia"),
            ("Mepps", "Aglia Long"),
            ("Mepps", "Comet"),
            ("Mepps", "Black Fury"),
            ("Mepps", "Lusox"),
            ("Blue Fox", "Vibrax Original"),
            ("Blue Fox", "Vibrax Shallow"),
            ("Blue Fox", "Super Vibrax"),
            ("Acme", "Kastmaster"),
            ("Acme", "Little Cleo"),
            ("DAM", "Effzett Standard"),
            ("DAM", "Effzett Twin"),
            ("Kosadaka", "Trace"),
            ("Kosadaka", "Wave"),
            ("Daiwa", "Silver Creek Spinner"),
            ("Rapala", "Minnow Spoon"),
            ("Savage Gear", "Caviar Spinner"),
            ("Savage Gear", "Sticklebait Spoon"),
        ),
    ),
    "soft-baits": LeafSpec(
        noun={
            "uk": "Силіконова приманка",
            "ru": "Силиконовая приманка",
            "en": "soft bait",
        },
        description={
            "uk": (
                "Силіконова приманка {brand} {series} із з'їдобного компаунда, тримає форму "
                "після десятка поклівок. Працює на джиг-головці, на офсетнику і на "
                "відводному повідці."
            ),
            "ru": (
                "Силиконовая приманка {brand} {series} из съедобного компаунда, держит форму "
                "после десятка поклёвок. Работает на джиг-головке, на офсетнике и на "
                "отводном поводке."
            ),
            "en": (
                "The {brand} {series} soft bait is moulded from an edible compound that "
                "holds its shape after a dozen bites. Fish it on a jig head, an offset hook "
                "or a drop shot."
            ),
        },
        price_band=(60, 320),
        variants=tuple(
            VariantSpec(
                code=f"{str(length).replace('.', '')}in",
                names={
                    "uk": f'{length}", {pieces} шт',
                    "ru": f'{length}", {pieces} шт',
                    "en": f"{length} in, {pieces} pcs",
                },
                attributes={"length_in": length, "pieces": pieces, "scent": "squid"},
            )
            for length, pieces in ((2.0, 12), (2.5, 12), (3.0, 10), (4.0, 7))
        ),
        lines=(
            ("Keitech", "Easy Shiner"),
            ("Keitech", "Swing Impact"),
            ("Keitech", "Swing Impact FAT"),
            ("Keitech", "Shad Impact"),
            ("Keitech", "Flapper Grub"),
            ("Reins", "Bubbring Shad"),
            ("Reins", "Rockvibe Shad"),
            ("Reins", "Fat G-Tail Grub"),
            ("Lucky John", "Tioga"),
            ("Lucky John", "Minnow"),
            ("Lucky John", "Long John"),
            ("Lucky John", "Hogy Shrimp"),
            ("Relax", "Kopyto Classic"),
            ("Relax", "Kopyto Racer"),
            ("Fanatik", "Larva"),
            ("Fanatik", "Boo"),
            ("Savage Gear", "Cannibal Shad"),
            ("Savage Gear", "Fat Vibe Crawl"),
        ),
    ),
    "mono-lines": LeafSpec(
        noun={"uk": "Волосінь", "ru": "Леска", "en": "monofilament line"},
        description={
            "uk": (
                "Монофільна волосінь {brand} {series} з рівним калібруванням по діаметру та "
                "низькою пам'яттю. Розтяг гасить ривок на вивільненні і пробачає різку "
                "підсічку."
            ),
            "ru": (
                "Монофильная леска {brand} {series} с ровной калибровкой по диаметру и "
                "низкой памятью. Растяжение гасит рывок на вываживании и прощает резкую "
                "подсечку."
            ),
            "en": (
                "The {brand} {series} monofilament is calibrated evenly along its diameter "
                "and holds little memory. Its stretch absorbs a lunge and forgives a hard "
                "strike."
            ),
        },
        price_band=(60, 420),
        variants=_lines(
            ("0.14", 150, "2.1"),
            ("0.16", 150, "2.7"),
            ("0.18", 150, "3.4"),
            ("0.20", 150, "4.1"),
            ("0.25", 150, "6.2"),
            ("0.30", 150, "8.5"),
        ),
        lines=(
            ("Sufix", "Superior"),
            ("Sufix", "Duraflex"),
            ("Sufix", "Elite"),
            ("Berkley", "Trilene XL"),
            ("Berkley", "Trilene Big Game"),
            ("Berkley", "Sensation"),
            ("Daiwa", "Justron"),
            ("Daiwa", "Samurai Mono"),
            ("Shimano", "Technium"),
            ("Shimano", "Catana Mono"),
            ("Owner", "Broad Line"),
            ("Varivas", "Super Trout Advance"),
            ("Kosadaka", "Krepix"),
            ("Salmo", "Hi-Tech Mono"),
        ),
    ),
    "braided-lines": LeafSpec(
        noun={"uk": "Шнур", "ru": "Шнур", "en": "braided line"},
        description={
            "uk": (
                "Плетений шнур {brand} {series} без розтягу передає дно і поклівку в руку. "
                "Щільне плетіння тримає круглий переріз і не махриться на ракушці."
            ),
            "ru": (
                "Плетёный шнур {brand} {series} без растяжения передаёт дно и поклёвку в "
                "руку. Плотное плетение держит круглое сечение и не махрится на ракушке."
            ),
            "en": (
                "The {brand} {series} braid has no stretch, so the bottom and the bite "
                "arrive in your hand. A tight weave keeps it round and stops it fraying on "
                "shell beds."
            ),
        },
        price_band=(240, 1500),
        variants=tuple(
            VariantSpec(
                code=f"{diameter.replace('.', '')}-{metres}",
                names={
                    "uk": f"{diameter} мм, {metres} м",
                    "ru": f"{diameter} мм, {metres} м",
                    "en": f"{diameter} mm, {metres} m",
                },
                attributes={
                    "diameter_mm": float(diameter),
                    "spool_length_m": metres,
                    "breaking_strength_kg": strength,
                    "strands": strands,
                },
            )
            for diameter, metres, strength, strands in (
                ("0.06", 135, 4.5, 4),
                ("0.08", 135, 6.0, 8),
                ("0.10", 150, 7.5, 8),
                ("0.13", 150, 9.5, 8),
                ("0.16", 150, 13.0, 8),
            )
        ),
        lines=(
            ("Sufix", "832 Advanced"),
            ("Sufix", "Performance Pro"),
            ("Sufix", "Matrix Pro"),
            ("Power Pro", "Original"),
            ("Power Pro", "Super 8 Slick"),
            ("Power Pro", "Z"),
            ("Daiwa", "J-Braid X4"),
            ("Daiwa", "J-Braid X8"),
            ("Daiwa", "Tournament 8"),
            ("Shimano", "Kairiki 4"),
            ("Shimano", "Kairiki 8"),
            ("Shimano", "Kairiki G5"),
            ("Varivas", "Avani Sea Bass"),
            ("Varivas", "High Grade PE"),
            ("Berkley", "Fireline"),
            ("Salmo", "Elite Braid"),
        ),
    ),
    "fluorocarbon": LeafSpec(
        noun={"uk": "Флюорокарбон", "ru": "Флюорокарбон", "en": "fluorocarbon line"},
        description={
            "uk": (
                "Флюорокарбон {brand} {series} практично невидимий у воді і стійкий до "
                "стирання об камінь. Ставиться повідцем там, де щупальна риба боїться "
                "шнура."
            ),
            "ru": (
                "Флюорокарбон {brand} {series} практически невидим в воде и устойчив к "
                "истиранию о камень. Ставится поводком там, где осторожная рыба боится "
                "шнура."
            ),
            "en": (
                "The {brand} {series} fluorocarbon is all but invisible underwater and "
                "shrugs off abrasion on rock. Use it as a leader where a shy fish refuses "
                "braid."
            ),
        },
        price_band=(180, 900),
        variants=_lines(
            ("0.16", 50, "2.0"),
            ("0.20", 50, "3.0"),
            ("0.25", 50, "4.4"),
            ("0.30", 50, "6.0"),
        ),
        lines=(
            ("Sufix", "Invisiline"),
            ("Berkley", "Trilene 100% Fluorocarbon"),
            ("Daiwa", "Tournament FC"),
            ("Daiwa", "Justron FC"),
            ("Shimano", "Aspire Fluorocarbon"),
            ("Varivas", "Fluoro Shock Leader"),
            ("Owner", "Broad FC"),
            ("Kosadaka", "Fluorocarbon Leader"),
        ),
    ),
    "single-hooks": LeafSpec(
        noun={"uk": "Гачки", "ru": "Крючки", "en": "single hooks"},
        description={
            "uk": (
                "Одинарні гачки {brand} {series} з хімічним заточенням жала і кованим "
                "піддівом. Пробивають щелепу з короткої підсічки і не розгинаються на "
                "трофеї."
            ),
            "ru": (
                "Одинарные крючки {brand} {series} с химической заточкой жала и кованым "
                "поддевом. Пробивают челюсть с короткой подсечки и не разгибаются на "
                "трофее."
            ),
            "en": (
                "The {brand} {series} single hooks are chemically sharpened and forged in "
                "the bend. They set on a short strike and do not open up on a big fish."
            ),
        },
        price_band=(30, 180),
        variants=_hooks((12, 10), (10, 10), (8, 10), (6, 8), (4, 8)),
        lines=(
            ("Owner", "50922 Cutting Point"),
            ("Owner", "53135 Iseama"),
            ("Owner", "S-59"),
            ("Owner", "Mosquito Light"),
            ("Gamakatsu", "LS-1010B"),
            ("Gamakatsu", "LS-5313F"),
            ("Gamakatsu", "Octopus"),
            ("Gamakatsu", "Worm 32"),
            ("Mustad", "Ultrapoint Grip Pin"),
            ("Mustad", "Classic Aberdeen"),
            ("VMC", "Spark Point Octopus"),
            ("Kosadaka", "Baitholder"),
        ),
    ),
    "treble-hooks": LeafSpec(
        noun={"uk": "Трійники", "ru": "Тройники", "en": "treble hooks"},
        description={
            "uk": (
                "Трійники {brand} {series} для заміни заводських на воблерах і блешнях. "
                "Товщина дроту підібрана так, щоб не збити гру приманки."
            ),
            "ru": (
                "Тройники {brand} {series} для замены заводских на воблерах и блёснах. "
                "Толщина проволоки подобрана так, чтобы не сбить игру приманки."
            ),
            "en": (
                "The {brand} {series} trebles replace the factory hooks on crankbaits and "
                "spoons. The wire gauge is chosen so that the lure keeps its action."
            ),
        },
        price_band=(45, 240),
        variants=_hooks((10, 5), (8, 5), (6, 5), (4, 4)),
        lines=(
            ("Owner", "ST-36BC"),
            ("Owner", "ST-41"),
            ("Owner", "ST-46"),
            ("Gamakatsu", "Treble 13B"),
            ("Gamakatsu", "Treble SP"),
            ("VMC", "9650 Bronze"),
            ("VMC", "7554 Barbarian"),
            ("Mustad", "Classic Treble"),
        ),
    ),
    "tackle-boxes": LeafSpec(
        noun={"uk": "Коробка", "ru": "Коробка", "en": "tackle box"},
        description={
            "uk": (
                "Рибальська коробка {brand} {series} з рухомими перегородками і замком, що "
                "не відкривається в рюкзаку. Корпус тримає форму під вагою спорядження."
            ),
            "ru": (
                "Рыболовная коробка {brand} {series} с подвижными перегородками и замком, "
                "который не открывается в рюкзаке. Корпус держит форму под весом "
                "снаряжения."
            ),
            "en": (
                "The {brand} {series} tackle box has movable dividers and a latch that will "
                "not spring open in a rucksack. The shell keeps its shape under load."
            ),
        },
        price_band=(150, 1100),
        variants=tuple(
            VariantSpec(
                code=f"{length}x{width}",
                names={
                    "uk": f"{length} x {width} x {height} мм",
                    "ru": f"{length} x {width} x {height} мм",
                    "en": f"{length} x {width} x {height} mm",
                },
                attributes={
                    "length_mm": length,
                    "width_mm": width,
                    "height_mm": height,
                    "compartments": compartments,
                },
            )
            for length, width, height, compartments in (
                (175, 105, 30, 6),
                (205, 145, 40, 8),
                (255, 190, 45, 12),
            )
        ),
        lines=(
            ("Meiho", "Versus VS-3010"),
            ("Meiho", "Versus VS-820"),
            ("Meiho", "Run Gun Case"),
            ("Meiho", "Slit Form Case"),
            ("Plano", "Guide Series 3600"),
            ("Plano", "Waterproof 3700"),
            ("Plano", "Edge Flex"),
            ("Flagman", "Tackle Box Double"),
            ("Flagman", "Armadale Box"),
            ("Carp Zoom", "Rig Box"),
        ),
    ),
    "landing-nets": LeafSpec(
        noun={"uk": "Підсак", "ru": "Подсачек", "en": "landing net"},
        description={
            "uk": (
                "Підсак {brand} {series} з прогумованою сіткою, яка не збиває слиз і не "
                "чіпляє гачки. Телескопічна ручка складається під довжину рюкзака."
            ),
            "ru": (
                "Подсачек {brand} {series} с прорезиненной сеткой, которая не сбивает слизь "
                "и не цепляет крючки. Телескопическая ручка складывается под длину рюкзака."
            ),
            "en": (
                "The {brand} {series} landing net uses a rubberised mesh that spares the "
                "fish's slime and does not catch hooks. The handle collapses to pack size."
            ),
        },
        price_band=(350, 1900),
        variants=tuple(
            VariantSpec(
                code=f"{handle.replace('.', '')}-{head}",
                names={
                    "uk": f"Ручка {handle} м, голова {head} см",
                    "ru": f"Ручка {handle} м, голова {head} см",
                    "en": f"{handle} m handle, {head} cm head",
                },
                attributes={"handle_length_m": float(handle), "head_cm": head, "mesh": "rubber"},
            )
            for handle, head in (("1.50", "40x40"), ("1.80", "50x50"), ("2.40", "60x50"))
        ),
        lines=(
            ("Rapala", "Foldable Net"),
            ("Flagman", "Feeder Net"),
            ("Flagman", "Tele Net"),
            ("Brain", "Apex Landing Net"),
            ("Carp Zoom", "Carp Landing Net"),
            ("Carp Zoom", "Method Net"),
            ("Kosadaka", "Rubber Coated Net"),
            ("Savage Gear", "Pro Folding Net"),
        ),
    ),
    "tools": LeafSpec(
        noun={"uk": "Інструмент", "ru": "Инструмент", "en": "tool"},
        description={
            "uk": (
                "Інструмент {brand} {series} із нержавіючої сталі, у комплекті шнур-"
                "страхувальник. Витягує гачок із пащі щуки, не залишаючи руку в риб'ячих "
                "зубах."
            ),
            "ru": (
                "Инструмент {brand} {series} из нержавеющей стали, в комплекте шнур-"
                "страховка. Достаёт крючок из пасти щуки, не оставляя руку в рыбьих зубах."
            ),
            "en": (
                "The {brand} {series} is made of stainless steel and ships with a lanyard. "
                "It takes a hook out of a pike's jaw without your hand going in after it."
            ),
        },
        price_band=(180, 1400),
        # One variant on purpose: a product sold in a single form still has one, and the
        # storefront must not grow a second code path for it (ADR 0009).
        variants=(
            VariantSpec(
                code="std",
                names={"uk": "Один розмір", "ru": "Один размер", "en": "One size"},
                attributes={"material": "stainless steel", "packaging": "blister"},
            ),
        ),
        lines=(
            ("Rapala", "Angler's Pliers"),
            ("Rapala", "Line Scissors"),
            ("Rapala", "Fish Gripper"),
            ("Owner", "Hook Remover"),
            ("Mustad", "Split Ring Pliers"),
            ("Savage Gear", "Braid Scissors"),
            ("Savage Gear", "Micro Jig Pliers"),
            ("Flagman", "Forceps"),
            ("Carp Zoom", "Digital Scale"),
            ("Kosadaka", "Crimping Pliers"),
        ),
    ),
}

IMAGE_SIZE = 800
IMAGE_BACKGROUNDS = (
    (26, 58, 79),
    (35, 78, 66),
    (94, 55, 45),
    (61, 47, 84),
    (33, 66, 92),
    (86, 72, 34),
    (48, 48, 56),
    (28, 82, 84),
)


def product_slug(brand: str, series: str) -> str:
    return slugify(f"{brand} {series}")


def catalogue_lines() -> list[tuple[str, str, str]]:
    """Every (category, brand, series) the seeder knows, in a fixed shuffled order.

    Shuffled once with a constant seed rather than read in table order, so that a run
    of any size covers every category instead of exhausting the first one.
    """
    lines = [
        (leaf_slug, brand, series)
        for leaf_slug, leaf in LEAVES.items()
        for brand, series in leaf.lines
    ]
    random.Random(ORDER_SEED).shuffle(lines)
    return lines


def _translated(field_name: str, texts: Text) -> dict[str, str]:
    return {f"{field_name}_{language}": text for language, text in texts.items()}


def ensure_categories() -> dict[str, Category]:
    """The fixed category tree, created once and reused on every later call.

    Module-level rather than a method, so that seed_benchmark can lay its own
    products under the same real tree instead of inventing a second one to keep in
    step with this one.
    """
    nodes: dict[str, Category] = {}

    def walk(spec: CategorySpec, parent: Category | None) -> None:
        node = Category.objects.filter(slug=spec.slug).first()
        if node is None:
            fields = {
                "slug": spec.slug,
                "name": spec.names["uk"],
                **_translated("name", spec.names),
            }
            if parent is None:
                node = Category.objects.add_root(create_kwargs=fields)
            else:
                node = Category.objects.add_child(parent, create_kwargs=fields)
        nodes[spec.slug] = node
        for child in spec.children:
            walk(child, node)

    for root in CATEGORY_TREE:
        walk(root, None)
    return nodes


def ensure_brands() -> dict[str, Brand]:
    """Every brand named in LEAVES, created once. See ensure_categories for why this
    is a module function and not a method: seed_benchmark reuses the same brands."""
    names = sorted({brand for leaf in LEAVES.values() for brand, _ in leaf.lines})
    return {
        name: Brand.objects.get_or_create(slug=slugify(name), defaults={"name": name})[0]
        for name in names
    }


def _placeholder_png(
    brand: str, series: str, position: int, background: tuple[int, int, int]
) -> bytes:
    """A flat coloured card with the model name on it, standing in for a photograph.

    The text is Latin on purpose: the font Pillow bundles carries no Cyrillic glyphs, and
    a manufacturer and a model designation are spelled the same in all three languages.
    """
    canvas = Image.new("RGB", (IMAGE_SIZE, IMAGE_SIZE), background)
    draw = ImageDraw.Draw(canvas)
    middle = IMAGE_SIZE // 2
    draw.rectangle((40, 40, IMAGE_SIZE - 40, IMAGE_SIZE - 40), outline=(255, 255, 255), width=3)
    draw.text(
        (middle, 320), brand, font=ImageFont.load_default(size=44), anchor="mm", fill=(255,) * 3
    )
    draw.multiline_text(
        (middle, 430),
        textwrap.fill(series, 18),
        font=ImageFont.load_default(size=56),
        anchor="mm",
        align="center",
        fill=(255,) * 3,
    )
    draw.text(
        (middle, 700),
        f"photo {position}",
        font=ImageFont.load_default(size=28),
        anchor="mm",
        fill=(200,) * 3,
    )
    buffer = BytesIO()
    canvas.save(buffer, format="PNG")
    return buffer.getvalue()


class Command(BaseCommand):
    help = "Seed a demo fishing tackle catalogue with categories, brands, products and stock."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--count",
            type=int,
            default=DEFAULT_PRODUCT_COUNT,
            help=f"How many products to seed (default {DEFAULT_PRODUCT_COUNT}).",
        )
        parser.add_argument(
            "--purge",
            action="store_true",
            help="Delete everything a previous run seeded, then stop.",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        started_at = time.monotonic()
        # The original column of a translated field follows whichever language is active,
        # so the language is pinned rather than inherited from whoever runs the command.
        with override(settings.MODELTRANSLATION_DEFAULT_LANGUAGE):
            if options["purge"]:
                self._purge()
            else:
                self._seed(options["count"])
        self.stdout.write(f"finished in {time.monotonic() - started_at:.1f} s")

    def _seed(self, count: int) -> None:
        lines = catalogue_lines()
        if count < 1 or count > len(lines):
            raise CommandError(f"--count must be between 1 and {len(lines)}, got {count}")

        categories = ensure_categories()
        brands = ensure_brands()
        created_products = 0
        created_variants = 0
        created_images = 0
        out_of_stock = 0

        for position, (leaf_slug, brand_name, series) in enumerate(lines[:count]):
            leaf = LEAVES[leaf_slug]
            slug = product_slug(brand_name, series)
            if Product.objects.filter(slug=slug).exists():
                continue

            rng = random.Random(slug)
            product = self._create_product(
                leaf, categories[leaf_slug], brands[brand_name], brand_name, series, slug, position
            )
            created_products += 1
            for variant in self._create_variants(product, leaf, brand_name, series, rng):
                created_variants += 1
                if self._stock_up(variant, rng) == 0:
                    out_of_stock += 1
            created_images += self._create_images(product, leaf, brand_name, series, rng)

        self.stdout.write(
            f"categories {Category.objects.count()}, brands {Brand.objects.count()}, "
            f"products +{created_products} (total {Product.objects.count()}), "
            f"variants +{created_variants}, images +{created_images}, "
            f"stock movements {StockMovement.objects.count()}, "
            f"variants left out of stock +{out_of_stock}"
        )

    def _create_product(
        self,
        leaf: LeafSpec,
        category: Category,
        brand: Brand,
        brand_name: str,
        series: str,
        slug: str,
        position: int,
    ) -> Product:
        names = {
            "uk": f"{leaf.noun['uk']} {brand_name} {series}",
            "ru": f"{leaf.noun['ru']} {brand_name} {series}",
            "en": f"{brand_name} {series} {leaf.noun['en']}",
        }
        descriptions = {
            language: text.format(brand=brand_name, series=series)
            for language, text in leaf.description.items()
        }
        fields: dict[str, Any] = {
            "name": names["uk"],
            "description": descriptions["uk"],
            **_translated("name", names),
            **_translated("description", descriptions),
        }
        if position % UKRAINIAN_ONLY_EVERY == UKRAINIAN_ONLY_EVERY - 1:
            fields.update(name_ru=None, name_en=None, description_ru=None, description_en=None)
        return Product.objects.create(slug=slug, category=category, brand=brand, **fields)

    def _create_variants(
        self, product: Product, leaf: LeafSpec, brand: str, series: str, rng: random.Random
    ) -> list[ProductVariant]:
        available = leaf.variants
        start = rng.randrange(0, max(1, len(available) - 1))
        length = rng.randint(1, min(4, len(available) - start))
        low, high = leaf.price_band
        base = rng.randrange(low, high, 10)

        variants = []
        for position, spec in enumerate(available[start : start + length]):
            step = position * (base // 12) if leaf.price_varies_by_variant else 0
            price = Decimal(base + step).quantize(Decimal("0.01"))
            variants.append(
                ProductVariant.objects.create(
                    product=product,
                    sku=f"{slugify(f'{brand} {series}')}-{spec.code}".upper()[:64],
                    name=spec.names["uk"],
                    price=price,
                    attributes=spec.attributes,
                    # available is authored in ascending size/diameter/number order
                    # (_sizes, _rods, _lines, _hooks preserve their argument order), and
                    # slicing keeps that order, so the loop index is already the shelf
                    # position a customer expects.
                    position=position,
                    **_translated("name", spec.names),
                )
            )
        return variants

    def _stock_up(self, variant: ProductVariant, rng: random.Random) -> int:
        """Give the variant its opening stock and return what is left on hand.

        Both ways of being out of stock are seeded, because the storefront has to render
        both: a variant nothing was ever received for, and one whose whole delivery has
        already shipped. Every one of them is a movement in the ledger -- demo data that
        wrote a counter directly would prove nothing about the path the shop uses.
        """
        roll = rng.random()
        if roll < 0.12:
            return 0
        if roll < 0.18:
            quantity = rng.randint(2, 8)
            record_movement(variant, MovementKind.RECEIPT, quantity, note="Opening stock (demo)")
            record_movement(variant, MovementKind.RESERVATION, quantity, note="Sold out (demo)")
            record_movement(variant, MovementKind.SHIPMENT, quantity, note="Sold out (demo)")
            return 0
        quantity = rng.randint(3, 60)
        record_movement(variant, MovementKind.RECEIPT, quantity, note="Opening stock (demo)")
        return quantity

    def _create_images(
        self, product: Product, leaf: LeafSpec, brand: str, series: str, rng: random.Random
    ) -> int:
        background = rng.choice(IMAGE_BACKGROUNDS)
        wanted = rng.randint(1, 3)
        for position in range(1, wanted + 1):
            alt_texts = {
                "uk": f"{leaf.noun['uk']} {brand} {series}, фото {position}",
                "ru": f"{leaf.noun['ru']} {brand} {series}, фото {position}",
                "en": f"{brand} {series} {leaf.noun['en']}, photo {position}",
            }
            image = ProductImage(
                product=product,
                alt_text=alt_texts["uk"],
                sort_order=position,
                **_translated("alt_text", alt_texts),
            )
            image.image.save(
                f"{product.slug}-{position}.png",
                ContentFile(_placeholder_png(brand, series, position, background)),
                save=False,
            )
            image.save()
        return wanted

    def _purge(self) -> None:
        lines = catalogue_lines()
        slugs = [product_slug(brand, series) for _, brand, series in lines]

        # The files are removed one by one because deleting a row leaves the object in
        # storage: Django stopped deleting files on delete() in 1.3 and never came back.
        files = 0
        for image in ProductImage.objects.filter(product__slug__in=slugs).iterator():
            image.image.delete(save=False)
            files += 1

        seeded = Product.objects.filter(slug__in=slugs)
        products = seeded.count()
        seeded.delete()

        brand_slugs = {slugify(brand) for _, brand, _ in lines}
        brands = Brand.objects.filter(slug__in=brand_slugs, products__isnull=True).delete()[0]

        # Deepest first, so that a parent is only considered once its seeded children are
        # gone. A node still holding products or a category somebody else added stays.
        categories = 0
        for slug in reversed(self._category_slugs()):
            node = Category.objects.filter(slug=slug, numchild=0, products__isnull=True).first()
            if node is not None:
                node.delete()
                categories += 1

        self.stdout.write(
            f"deleted: products {products}, image files {files}, brands {brands}, "
            f"categories {categories}"
        )

    def _category_slugs(self) -> list[str]:
        """Every seeded category slug, parents before their children."""
        slugs: list[str] = []

        def walk(spec: CategorySpec) -> None:
            slugs.append(spec.slug)
            for child in spec.children:
                walk(child)

        for root in CATEGORY_TREE:
            walk(root)
        return slugs
