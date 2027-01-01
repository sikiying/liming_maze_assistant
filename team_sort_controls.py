"""Visual evidence for team editors, their sorting dialog and character details."""
from __future__ import annotations

import cv2
import numpy as np

from team_grid_plan import (_DESC, _ORDER, _TITLE, _mask, _matches,
                            team_grid_all_filters, team_grid_order_matches)


# Only small, binary UI glyphs are retained. No portraits or full captures.
_DETAIL_TITLE = _mask(72, 22,  # 角色详情
    '00000000000000000000000000000000000000000000000004000000e000380061840c0e01ff803fe070c40cff'
    '03870071c011ce0c7f078700c0c000fe0e1e0fffe1c3c000301c0e079c61c79020301cff071c61c71870381cff'
    '07ffe1c61833ff1c00071c61c61830380c60071c61c71830300c60071c61fff030300cff071c61c000337c0ce0'
    '071c61c00433ff0ce0061861c00438300cff041861fffc38300ce0081860fffc30300440000000000000000000'
    '000000000000000000000000000000000000')
_DETAIL_CONFIRM = _mask(40, 22,  # Dark 确认 on the white lower button
    'ffffffffffffffffffffffffffffffffffffffffffcff1f9ffe380f8f9ffe300fdf9fff338fff9ffe3003bf9ff'
    'e30031f9ffe0313cf0ffc0003cf0ffc0003cf07fc0313cf07fe0003cf23fe0003ce33fe0313c471fe0313c0f0f'
    'f0393c8f8ffefc7fbfdfffffffffffffffffffff')
_SORT_TITLE = _mask(40, 20,  # 分类
    '00000000000000000000004400060001c600c62001820006000301000e00030183fff80600c07fe00c00e03e'
    '6013ffe1c63801c380060000c1800e0001c183fff801c1800f000181800e0001018019c00203806078000300'
    'c03800000000000000000000')
_SORT_HIGH_LOW = _mask(60, 18,  # 从高到低
    'fffffffffffffffffffffffffffffffffffcff9fdff8ff3cfc01e03dc003f3cfffff1edc98ff3cfcf9f365c9'
    'dff3cfc79e765c98ff18fc01e0058803f00fc00f0c58803f007800f8e5c9dfe2071066065c9dfe63322470ed'
    'c9cfef3323078fdc803ee792006079c823fff93fcf0f9cd23ffffffcffffefffffffffffffffffffffffffff'
    'ffffff')
_SORT_FORMATION = _mask(60, 18,  # 编组顺序
    'fffffffffffffffffffffffffffffff7dffffff7fff7ff703ccee677f00fe601ccc6001c003e079c0e6001c8'
    '07c07900c6001cee7c2030406010cee7e201cce6010ce1fe601cce6010cc03ce019cc6010c803ec011cc6010'
    'cf1bf80184e6421cf3ff801c0e6661cf3fcd811803e2cfe3ffffffc07f7fff7fffffffffffffffffffffffff'
    'ffffff')
_SORT_CONFIRM = _mask(40, 22,  # 确认
    'ffffffffffff80f8183f0000000006000c0101000f9f8181000f9f8081800630804180063fc00180063fe001'
    '8007b33381800ffb7181c00efb7181c00ef33183c006fb7187e006fb71862006fb71f63007e371cc3802e371'
    'c8180023e0101c000000000000000000000000000000')
_SORT_FILTER = _mask(21, 17,  # Overlapping blue cards of the adjacent filter
    '000000000000fff007ffc07ffe0ffff0dfff847ffc23ffe11fff08fff043ff0300601fff007ff02000010000'
    '10')


def _sort_label(img, x, y, mask, minimum):
    # The narrow annotated captures have up to six pixels of horizontal
    # offset after normalization. Match each label within its own control.
    h, w = mask.shape
    crop = img[y-6:y+h+6, x-8:x+w+8]
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    return cv2.minMaxLoc(cv2.matchTemplate(gray, mask, cv2.TM_CCOEFF_NORMED))[1] >= minimum


def _sort_blue(crop):
    b, g, r = cv2.split(crop.astype(np.int16))
    return ((b - r > 50) & (b > 174) & (g > 80) & (g < 213)).astype(np.uint8)


def _sort_screen(img):
    return isinstance(img, np.ndarray) and img.dtype == np.uint8 and img.shape == (469, 833, 3)


def team_role_detail(img) -> bool:
    """Distinguish 角色详情 from 角色选择 without using the character's artwork."""
    if not _sort_screen(img):
        return False
    b, g, r, _ = cv2.mean(img[29:45, 485:718])
    if b < 173 or b - r < 65 or not 75 < g < 195:
        return False
    title = cv2.cvtColor(img[20:54, 372:460], cv2.COLOR_BGR2GRAY)
    _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(title, _DETAIL_TITLE, cv2.TM_CCOEFF_NORMED))
    if score < .64:
        return False
    # Check 详情 at the same alignment independently of the shared 角色 prefix.
    suffix = title[y:y+22, x+36:x+72]
    if cv2.matchTemplate(suffix, _DETAIL_TITLE[:, 36:], cv2.TM_CCOEFF_NORMED)[0, 0] < .58:
        return False
    # One of 属性值 / 技能 / 简介 is selected, even if a stray tap switched tabs.
    tabs = sorted(float(_sort_blue(img[124:137, cx-46:cx+46]).mean()) for cx in (485, 610, 735))
    return tabs[1] < .28 and tabs[2] > .45


def team_detail_confirm_label(img) -> bool:
    return _sort_screen(img) and _sort_label(img, 396, 404, _DETAIL_CONFIRM, .62)


def team_sort_entry(img) -> bool:
    """Normal team editor only. Accept either direction and any sort/filter caption."""
    if (not _sort_screen(img) or not _sort_label(img, 376, 25, _TITLE, .68)
            or cv2.mean(img[25:48, 376:456])[0] < 175
            or cv2.mean(img[66:86, 614:696])[1] < 184):
        return False
    return _sort_buttons(img, 0)


def _sort_buttons(img, dy):
    # Both buttons move down together to make room for the Boss team tabs.
    bar = 1 - _sort_blue(img[62+dy:91+dy, 669:705])
    cards = _sort_blue(img[62+dy:91+dy, 769:806])
    def matches(crop, ref, threshold):
        return cv2.minMaxLoc(cv2.matchTemplate(crop, ref, cv2.TM_CCOEFF_NORMED))[1] >= threshold
    return (matches(cards, _SORT_FILTER, .67)
            and any(matches(bar, ref, .70) for ref in (_DESC, _DESC[::-1], _DESC[::-1, ::-1])))


def boss_sort_tab(img) -> int:
    """Return the single active Boss tab, only on an unfiltered editor with both controls."""
    if (not team_grid_all_filters(img, boss_mode=True)
            or cv2.mean(img[125:145, 614:696])[1] < 184 or not _sort_buttons(img, 59)):
        return 0
    # Use the same three tab interiors and color limits as the editor's tab
    # guard. A transition with no gold tab or overlapping highlights is unsafe.
    active = 0
    for tab, cx in enumerate((83, 185, 289), 1):
        h, s, v = cv2.split(cv2.cvtColor(img[63:90, cx-39:cx+40], cv2.COLOR_BGR2HSV))
        gold = np.mean((h >= 15) & (h <= 40) & (s >= 80) & (v >= 150))
        if gold >= .25:
            if active:
                return 0
            active = tab
        elif gold > .12 or np.mean((s <= 70) & (v >= 180)) < .30:
            return 0
    return active


def boss_sort_entry(img) -> bool:
    """Verify the Boss sort button at (655, 135), independently of its current sort."""
    return bool(boss_sort_tab(img))


def boss_formation_descending(img) -> bool:
    """Verify the four 编组顺序 glyphs and decreasing bars on the Boss toolbar."""
    return boss_sort_entry(img) and team_grid_order_matches(img, boss_mode=True)


def team_formation_descending(img) -> bool:
    """Verify the normal editor's active sort only, independently of both filters."""
    if not team_sort_entry(img):
        return False
    # Keep all four glyphs and the icon in the same alignment. The thumbnail
    # provided by the user has a five-pixel offset on the right of the screen.
    return any(_matches(img, 614 + shift, 69, _ORDER, .71, glyphs=4)
               and _matches(img, 677 + shift, 68, _DESC, .76, blue=25)
               for shift in (0, 5))


def _sort_radio(img, x, y):
    """Find the outlined circle before reading the center. Unknown is not unchecked."""
    patch = img[y-30:y+31, x-30:x+31]
    dark = (cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY) < 222).astype(np.uint8)
    contours, _ = cv2.findContours(dark, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    for contour in contours:
        left, top, w, h = cv2.boundingRect(contour)
        cx, cy = left + w // 2, top + h // 2
        if (not 33 <= w <= 41 or not 33 <= h <= 41 or abs(w-h) > 4
                or abs(cx-30) > 8 or abs(cy-30) > 6
                or not .66 <= cv2.contourArea(contour) / (w*h) <= .84):
            continue
        center = patch[cy-6:cy+7, cx-6:cx+7]
        if _sort_blue(center).mean() > .85:
            return True
        if (center.min(axis=2) >= 216).mean() > .90:
            return False
    return None


def team_sort_title(img) -> bool:
    """A partially obscured 分类 dialog can veto other actions, never authorize a tap."""
    if not _sort_screen(img) or not _sort_label(img, 401, 27, _SORT_TITLE, .55):
        return False
    for x in (361, 454):
        b, g, r, _ = cv2.mean(img[31:42, x:x+28])
        if b < 175 or b - r < 70 or not r < g < b:
            return False
    return True


def team_sort_labels(img) -> bool:
    """Identify the specific modal even when a radio does not resolve."""
    return (team_sort_title(img) and _sort_label(img, 89, 105, _SORT_HIGH_LOW, .50)
            and _sort_label(img, 663, 343, _SORT_FORMATION, .50))


def team_sort_dialog(img) -> dict | None:
    """Recognize 分类 at its original scroll position; report checked states and confirmation."""
    if not team_sort_labels(img):
        return None
    descending = _sort_radio(img, 67, 114)
    ascending = _sort_radio(img, 258, 114)
    formation = _sort_radio(img, 641, 352)
    if (None in (descending, ascending, formation) or descending == ascending
            or _sort_radio(img, 67, 198) is None or _sort_radio(img, 641, 198) is None):
        return None
    # A blue background alone is insufficient. The title and both flanks
    # of the confirmation button must be visible at the expected location.
    confirm = (_sort_label(img, 492, 405, _SORT_CONFIRM, .50)
               and np.count_nonzero(img[406:426, 490:536].min(axis=2) > 204) >= 20
               and all(_sort_blue(img[408:426, x:x+36]).mean() >= .80 for x in (440, 549)))
    return dict(descending=descending, formation=formation, confirm=bool(confirm))
