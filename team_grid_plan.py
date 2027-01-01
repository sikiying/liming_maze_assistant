"""Predicted candidate cells for the CN labyrinth team editor.

Cells are one-based, across the whole unfiltered list, including marked NPCs.
They guide scrolling only. The caller verifies the roster, current viewport,
visible portrait and selection state before any action.
"""
from __future__ import annotations

from itertools import groupby
from types import MappingProxyType

import cv2
import numpy as np


GRID_COLUMNS = 8
DATABASE_VERSION = '202612311604'
DATABASE_SHA256 = '44dbbe2f7fdbdc78796929944241d5aeacbf6452f77abd42a7bfb29f606bfbb7'

# CN unit_data joined to unit_rarity, limited to config/role_weights.json db_unit_id.
# The offline baseline test contains the exact query. Ship these small static rows
# so the client never needs the master DB, a working directory or a network call.
# Each tuple is (unit_id, search_area_width, max(rarity)).
_CATALOG = (
    (100101, 200, 6), (100201, 800, 6), (100301, 250, 6), (100401, 205, 6), (100501, 185, 6),
    (100601, 570, 6), (100701, 125, 6), (100801, 805, 6), (100901, 440, 6), (101001, 795, 6),
    (101101, 700, 6), (101201, 755, 6), (101301, 740, 6), (101401, 730, 6), (101501, 735, 6),
    (101601, 705, 6), (101701, 145, 6), (101801, 715, 6), (102001, 360, 6), (102101, 240, 6),
    (102201, 575, 6), (102301, 210, 6), (102501, 720, 6), (102601, 550, 6), (102701, 230, 6),
    (102801, 430, 6), (102901, 160, 6), (103001, 415, 6), (103101, 365, 6), (103201, 180, 6),
    (103301, 395, 6), (103401, 405, 6), (103601, 810, 6), (103701, 220, 6), (103801, 710, 6),
    (104001, 785, 6), (104201, 790, 6), (104301, 165, 6), (104401, 425, 6), (104501, 130, 6),
    (104601, 215, 6), (104701, 135, 6), (104801, 420, 6), (104901, 285, 6), (105001, 760, 6),
    (105101, 565, 6), (105201, 105, 6), (105301, 410, 6), (105401, 195, 6), (105501, 510, 6),
    (105601, 158, 6), (105701, 245, 6), (105801, 155, 6), (105901, 500, 6), (106001, 750, 6),
    (106101, 162, 6), (106301, 625, 6), (106401, 368, 6), (106501, 168, 6), (106601, 197, 6),
    (106701, 727, 5), (106801, 560, 5), (106901, 660, 5), (107001, 660, 5), (107101, 290, 6),
    (107501, 235, 6), (107601, 535, 6), (107701, 775, 5), (107801, 780, 6), (107901, 225, 5),
    (108001, 495, 5), (108101, 440, 5), (108201, 590, 5), (108301, 815, 5), (108401, 770, 5),
    (108501, 295, 5), (108601, 190, 5), (108701, 170, 6), (108801, 745, 6), (108901, 153, 6),
    (109001, 187, 5), (109101, 385, 5), (109201, 630, 5), (109301, 640, 5), (109401, 525, 5),
    (109501, 140, 5), (109601, 175, 5), (110001, 705, 5), (110101, 715, 5), (110301, 585, 5),
    (110401, 180, 5), (110501, 425, 5), (110601, 792, 5), (110701, 680, 5), (110801, 185, 5),
    (110901, 222, 5), (111001, 807, 5), (111101, 820, 5), (111201, 212, 5), (111301, 365, 5),
    (111401, 765, 5), (111501, 265, 5), (111601, 418, 5), (111701, 255, 5), (111801, 248, 5),
    (111901, 159, 5), (112001, 690, 5), (112101, 722, 5), (112201, 730, 5), (112301, 712, 5),
    (112701, 422, 5), (112801, 390, 5), (112901, 730, 5), (113001, 508, 5), (113101, 192, 5),
    (113201, 256, 5), (113301, 468, 5), (113401, 567, 5), (113501, 697, 5), (113601, 182, 5),
    (113701, 530, 5), (113801, 531, 5), (113901, 152, 5), (114001, 375, 5), (114101, 186, 5),
    (114201, 528, 5), (114301, 402, 5), (114401, 189, 5), (114501, 150, 5), (114601, 408, 5),
    (114701, 138, 5), (115001, 562, 5), (115501, 533, 5), (115601, 578, 5), (115701, 738, 5),
    (115801, 173, 5), (115901, 166, 5), (116001, 645, 5), (116201, 184, 5), (116301, 223, 5),
    (116401, 808, 5), (116501, 252, 5), (116601, 169, 5), (116701, 527, 5), (116801, 216, 5),
    (116901, 275, 5), (117001, 407, 5), (117101, 163, 5), (117201, 417, 5), (117301, 520, 5),
    (117401, 355, 5), (117501, 552, 5), (117601, 798, 5), (117701, 156, 5), (117801, 518, 5),
    (117901, 761, 5), (118001, 751, 5), (118101, 782, 5), (118201, 730, 5), (118501, 787, 5),
    (118601, 826, 5), (119001, 714, 5), (119101, 143, 5), (119201, 397, 5), (119301, 762, 5),
    (119901, 302, 5), (120001, 190, 5), (120701, 283, 5), (120801, 193, 5), (120901, 424, 5),
    (121001, 164, 5), (121101, 588, 5), (121201, 260, 5), (121301, 731, 5), (121401, 742, 5),
    (121501, 590, 5), (121601, 292, 5), (121901, 293, 5), (122001, 380, 5), (122101, 731, 5),
    (122201, 419, 5), (122301, 564, 6), (122401, 264, 5), (122501, 250, 5), (122601, 554, 5),
    (122701, 812, 5), (122801, 237, 5), (122901, 361, 5), (123001, 746, 5), (123101, 793, 5),
    (123201, 256, 5), (123301, 350, 5), (123501, 583, 5), (123601, 262, 5), (123701, 741, 5),
    (123801, 238, 5), (123901, 183, 5), (124001, 438, 5), (124101, 433, 5), (124201, 144, 5),
    (124501, 707, 5), (124601, 698, 5), (124701, 590, 5), (124801, 423, 5), (124901, 170, 5),
    (125001, 221, 5), (125101, 825, 5), (125201, 463, 5), (125301, 752, 5), (125401, 710, 5),
    (125501, 443, 5), (125601, 267, 5), (125701, 579, 5), (125801, 464, 5), (126001, 406, 5),
    (126101, 480, 5), (126201, 568, 5), (126301, 456, 5), (126401, 373, 5), (126501, 740, 5),
    (126601, 650, 5), (126701, 224, 5), (126801, 159, 5), (126901, 682, 5), (127001, 133, 5),
    (127101, 255, 5), (127201, 804, 5), (127301, 750, 5), (127501, 304, 5), (127601, 157, 5),
    (127701, 693, 5), (127801, 706, 5), (127901, 372, 5), (128001, 723, 5), (128301, 191, 5),
    (128401, 801, 5), (128501, 739, 5), (128701, 226, 5), (128801, 194, 5), (128901, 772, 5),
    (129001, 800, 5), (129301, 708, 5), (129401, 188, 5), (129501, 247, 5), (129601, 550, 5),
    (129701, 540, 5), (129801, 269, 5), (129901, 294, 5), (130001, 150, 5), (130101, 535, 5),
    (130201, 371, 5), (130701, 563, 5), (130801, 558, 5), (130901, 440, 5), (131001, 702, 5),
    (131101, 165, 5), (131201, 753, 5), (131601, 399, 5), (131701, 743, 5), (131801, 709, 5),
    (132201, 721, 5), (132301, 754, 5), (132401, 501, 5), (132501, 636, 5), (132801, 750, 5),
    (132901, 748, 5), (133001, 234, 5), (133101, 154, 5), (133201, 296, 5), (133501, 718, 5),
    (133601, 445, 5), (133701, 717, 5), (133801, 759, 5), (133901, 228, 5), (134001, 746, 5),
    (134301, 778, 5), (134401, 773, 5), (134501, 719, 5), (134601, 526, 5), (134701, 490, 5),
    (134801, 485, 5), (134901, 196, 5), (135001, 785, 5), (135101, 143, 5), (135201, 548, 5),
    (135301, 413, 5), (135401, 553, 5), (135501, 213, 5), (135601, 198, 5), (135701, 291, 5),
    (135801, 830, 5), (135901, 219, 5), (136001, 732, 5), (136201, 198, 5), (136301, 655, 5),
    (136401, 382, 5), (136501, 151, 5), (137101, 566, 5), (137401, 688, 5), (137601, 733, 5),
    (180101, 199, 5), (180201, 767, 5),
    (180301, 377, 5), (180401, 155, 5), (180501, 555, 5), (180601, 747, 5), (180701, 732, 5),
    (180801, 465, 5), (180901, 421, 5), (181001, 577, 5), (181101, 551, 5), (181201, 368, 5),
)
SEARCH_AREA_WIDTH = MappingProxyType({uid: width for uid, width, _ in _CATALOG})
MAX_RARITY = MappingProxyType({uid: stars for uid, _, stars in _CATALOG})


def _validated_ids(owned_units):
    # Never omit an unknown NPC or quietly deduplicate: either shifts later cells.
    if not isinstance(owned_units, list) or not 0 < len(owned_units) <= len(_CATALOG):
        return ()
    seen = set()
    for item in owned_units:
        if not isinstance(item, dict):
            return ()
        uid, kind = item.get('unitId'), item.get('unitType')
        if (type(uid) is not int or uid not in SEARCH_AREA_WIDTH or uid in seen
                or type(kind) is not int or kind not in (1, 2)):
            return ()
        seen.add(uid)
    return seen


def _cell(index):
    row, col = divmod(index, GRID_COLUMNS)
    return row + 1, col + 1


def predict_team_grid(owned_units) -> dict[int, tuple[tuple[int, int], ...]]:
    """For 编组顺序 descending, give each unit all cells sharing its standing value.

    A singleton is a unique predicted cell. Tied units share the same tuple,
    even when their range spans two rows. Invalid inputs disable prediction.
    """
    units = sorted(_validated_ids(owned_units), key=SEARCH_AREA_WIDTH.get, reverse=True)
    cells = {}
    for _, group in groupby(units, key=SEARCH_AREA_WIDTH.get):
        tied = tuple(group)
        start = len(cells)
        choices = tuple(_cell(start + i) for i in range(len(tied)))
        for uid in tied:
            cells[uid] = choices
    return cells


def predict_star_grid(owned_units) -> dict[int, tuple[tuple[int, int], ...]]:
    """Alternative hypothesis only: maximum catalog rarity, then ID, both descending.

    The catalog maximum need not be a card's displayed rarity. The caller must
    validate this order against observations before using it to guide a scroll.
    """
    units = sorted(_validated_ids(owned_units), key=lambda uid: (MAX_RARITY[uid], uid), reverse=True)
    return {uid: (_cell(index),) for index, uid in enumerate(units)}


# Binary glyph masks averaged from normalized team_setup_selected_dark,
# team_setup_retry_live and boss_team2_selected. Tests reproduce the masks
# from those fixtures. The Boss toolbar is 59 px lower, the title is fixed.
def _mask(width, height, bits):
    raw = np.frombuffer(bytes.fromhex(bits), dtype=np.uint8)
    return np.unpackbits(raw, count=width * height).reshape(height, width)


_TITLE = _mask(80, 23,  # 队伍编组
    '0000000000000000000000000000000000000000000000000000000000000000000000000000000000030020'
    '00181802000007e30067fc18ff0638c006630061803181863060066300418025818cb060064300c1802d8189'
    'b06006c300c1807dff1bbfe0068381c38019800f3060064381c3dc1180023060066380c30c31ff8430600622'
    'c0c30c21d28c3060062640c30c79d29f3fe0066660c30c017f80306006ec20c30c035e803060060830c30c02'
    '52813060061818c70c72529e30600630184ffe0041807ff00000000000000000000000000000000000000000'
    '00000000000000000000')
_ALL_TAB = _mask(36, 20,  # Selected 全部 element tab
    '0000000000000000000000000000000000000030020e000780f9b000c60892001830892007838910000301fb'
    '2000300012000300d930007818d30003018d30003018d2003ff1990000000010000000000000000000000000'
    '0000')
_ORDER = _mask(48, 15,  # 编组顺序
    'ffffffffffffffffffffffffef7effffffdfc80cc1801c01c1cc1d823801c00809801901c01801804983c80c'
    '9d800987c80c898008018008818009c9f00f9d8019cfc00818a21bcfd5cd80f0db8fffffffffffffffffffff'
    'ffff')
_DESC = _mask(20, 17,  # Three blue bars of decreasing length
    'fffffffffff0001e0001f0001ffffffffffe003fe003ff007fffffffffffe0fffe0ffff0ffffffffffffe0')
_ALL_FILTER = _mask(26, 15,  # 全部 on the right
    'ffffffffffffffdfefffe3e003f23805f9c7697c00801fe7e017f9fc24f80e413f9f980fe7e61fc01827ffff'
    'fffffffffc')


def _matches(frame, x, y, mask, minimum, *, blue=0, glyphs=1):
    # Allow two pixels of normalization jitter. Require actual blue where
    # expected: grayscale shape alone cannot distinguish selected tab states.
    h, w = mask.shape
    area = frame[y-2:y+h+2, x-2:x+w+2]
    gray = cv2.cvtColor(area, cv2.COLOR_BGR2GRAY)
    score = cv2.matchTemplate(gray, mask, cv2.TM_CCOEFF_NORMED)
    _, best, _, (dx, dy) = cv2.minMaxLoc(score)
    if best < minimum:
        return False
    if glyphs > 1:
        # A label sharing three of the four characters can still correlate
        # highly as a whole. All glyphs must agree at the same alignment.
        aligned = gray[dy:dy+h, dx:dx+w]
        step = w // glyphs
        for col in range(0, w, step):
            char = aligned[:, col:col+step]
            ref = mask[:, col:col+step]
            if cv2.matchTemplate(char, ref, cv2.TM_CCOEFF_NORMED)[0, 0] < .66:
                return False
    if blue:
        b, _, r, _ = cv2.mean(area[dy:dy+h, dx:dx+w])
        return b - r >= blue
    return True


def team_grid_all_filters(frame, *, boss_mode=False) -> bool:
    """Require the team page and both 全部 filters, regardless of sort order."""
    if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8
            or frame.shape != (469, 833, 3) or type(boss_mode) is not bool):
        return False
    dy = 59 if boss_mode else 0
    # An unobscured filter has a white gap after the two characters. This also
    # rejects dimmed dialogs and captions starting with 全部 but continuing.
    gap = frame[70+dy:83+dy, 744:774]
    return (cv2.mean(gap)[1] >= 227 and np.count_nonzero(gap[:, :, 1] < 195) <= 4
            and _matches(frame, 376, 25, _TITLE, .74, blue=60)
            and _matches(frame, 46, 67+dy, _ALL_TAB, .63, blue=72)
            and _matches(frame, 714, 69+dy, _ALL_FILTER, .75, glyphs=2))


def team_grid_order_matches(frame, *, boss_mode=False) -> bool:
    """Only the unfiltered team editor in 编组顺序 descending, normalized BGR."""
    if not team_grid_all_filters(frame, boss_mode=boss_mode):
        return False
    dy = 59 if boss_mode else 0
    return (_matches(frame, 614, 69+dy, _ORDER, .78, glyphs=4)
            and _matches(frame, 677, 68+dy, _DESC, .82, blue=25))
