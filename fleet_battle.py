"""Fleet Battle（艦隊戦）：OOPで作るターン制ASCII海戦ゲーム（Python標準ライブラリのみ）。

拡張ポイント：WEAPONS と Weapon.targets()/Weapon.scan_cells()、
             Ship のサブクラス、CPU の選択ロジック。

ゲーム全体を理解しなくても、新兵装なら既存の CrossTorpedo を参考に作れる。
"""
from __future__ import annotations

import argparse
from collections import Counter, deque
from dataclasses import dataclass, field
import random
import time

SIZE = 9
RADAR_LIFETIME = 2  # 索敵した後のプレイヤー行動2回まで表示
SHIPS_PER_FLEET = 3  # 編成可能な隻数。2隻編成でも開始できる
SUNK_SHIPS_COUNT_FOR_NEAR = False  # Trueなら撃沈済みの船体も至近弾の判定対象にする
DIRECTIONS = ((1, 0), (-1, 0), (0, 1), (0, -1))
NEIGHBORS = [(dx, dy) for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dx or dy]


def in_bounds(p, size=SIZE):
    return 0 <= p[0] < size and 0 <= p[1] < size


def cells_in_rect(center, width, height):
    x, y = center
    return [(x + dx, y + dy)
            for dy in range(-(height // 2), height - height // 2)
            for dx in range(-(width // 2), width - width // 2)]


@dataclass
class Ship:
    name: str = '艦艇'
    symbol: str = 'S'
    width: int = 1
    height: int = 2
    weapons: tuple[str, ...] = ('torpedo',)
    positions: set[tuple[int, int]] = field(default_factory=set)
    hits: set[tuple[int, int]] = field(default_factory=set)

    def is_sunk(self):
        return bool(self.positions) and self.positions <= self.hits

    def is_alive(self):
        return bool(self.positions) and not self.is_sunk()

    def is_submarine(self):
        return isinstance(self, (AttackSubmarine, StandardSubmarine, NuclearSubmarine))

    def place(self, x, y, rotated=False):
        w, h = (self.height, self.width) if rotated else (self.width, self.height)
        return {(x + dx, y + dy) for dy in range(h) for dx in range(w)}


class AttackSubmarine(Ship):
    def __init__(self):
        super().__init__('攻撃型潜水艦', 'A', 1, 2, ('torpedo', 'cross'))


class StandardSubmarine(Ship):
    def __init__(self):
        super().__init__('通常型潜水艦', 'S', 1, 3, ('torpedo', 'double'))


class NuclearSubmarine(Ship):
    def __init__(self):
        super().__init__('原子力潜水艦', 'N', 1, 4, ('torpedo',))


class Carrier(Ship):
    def __init__(self):
        super().__init__('空母', 'C', 2, 4, ('radar',))


class Scout(Ship):
    def __init__(self):
        super().__init__('偵察機', 'P', 1, 1, ('radar', 'wide_radar', 'directional_radar'))


class SubmarineChaser(Ship):
    """駆潜艇：2マスの対潜艦。生存中は周囲1マスに常時パッシブソナー。"""
    def __init__(self):
        super().__init__('駆潜艇', 'H', 1, 2, ('depth_charge',))

    def sonar_area(self, size=SIZE):
        """船体の外周1マス（横置きなら4x3、縦置きなら3x4）。"""
        if not self.is_alive():
            return set()
        return {(x + dx, y + dy) for x, y in self.positions
                for dx in (-1, 0, 1) for dy in (-1, 0, 1)
                if in_bounds((x + dx, y + dy), size)}


SHIP_TYPES = {
    '1': AttackSubmarine, '2': StandardSubmarine, '3': NuclearSubmarine,
    '4': Carrier, '5': Scout, '6': SubmarineChaser,
}


class Weapon:
    key = ''
    name = ''
    limit = None  # None: 無制限
    kind = 'attack'

    def targets(self, center):
        return [center]

    def scan_cells(self, center, direction=None, size=SIZE):
        return []


class Torpedo(Weapon):
    key, name, limit = 'torpedo', '通常魚雷', None


class DoubleTorpedo(Weapon):
    key, name, limit = 'double', '二連装魚雷', 3

    def targets(self, center):
        # 二連装は攻撃指定を2回行うため、Game側で別々の座標を受け取る
        return [center]


class CrossTorpedo(Weapon):
    key, name, limit = 'cross', '十字魚雷', 2

    def targets(self, center):
        x, y = center
        return [center] + [(x + dx, y + dy) for dx, dy in DIRECTIONS]


class DepthCharge(Weapon):
    key, name, limit = 'depth_charge', '爆雷(2x2・対潜専用)', None

    def targets(self, center):
        x, y = center
        return [(x + dx, y + dy) for dy in (0, 1) for dx in (0, 1)]


class BasicRadar(Weapon):
    key, name, limit, kind = 'radar', '通常レーダー(3x3)', None, 'scan'

    def scan_cells(self, center, direction=None, size=SIZE):
        return cells_in_rect(center, 3, 3)


class WideRadar(Weapon):
    key, name, limit, kind = 'wide_radar', '広域レーダー(5x5)', 1, 'scan'

    def scan_cells(self, center, direction=None, size=SIZE):
        return cells_in_rect(center, 5, 5)


class DirectionalRadar(Weapon):
    key, name, limit, kind = 'directional_radar', '方向レーダー(横1行/縦1列)', 2, 'scan'

    def scan_cells(self, center, direction=None, size=SIZE):
        # 指定座標を通る行または列の全マスを索敵。狭いデバッグ盤面にも対応。
        if direction in ('row', 'horizontal', 'h', 'a', 'd') or direction in ((-1, 0), (1, 0)):
            return [(x, center[1]) for x in range(size)]
        if direction in ('column', 'vertical', 'v', 'w', 's') or direction in ((0, -1), (0, 1)):
            return [(center[0], y) for y in range(size)]
        raise ValueError('探索方向は横1行(row)または縦1列(column)を指定してください。')


# TODOの例：新しい魚雷を作るには Weapon を継承して targets() を変更し、
# WEAPONS に登録し、Shipサブクラスの weapons に key を追加する。
WEAPONS = {w.key: w() for w in (Torpedo, DoubleTorpedo, CrossTorpedo, DepthCharge,
                                BasicRadar, WideRadar, DirectionalRadar)}


@dataclass
class RadarContact:
    """座標ごとの一時的な探知情報。艦影の有無と残り寿命を保持する。"""
    detected: bool
    remaining: int = RADAR_LIFETIME


class Fleet:
    def __init__(self, ships, size=SIZE):
        self.ships = ships
        self.size = size

        # 艦隊内の兵装ごとの搭載数を集計
        weapon_counts = Counter(
            key for ship in self.ships for key in ship.weapons
        )

        # 基本使用回数×搭載艦艇数
        # 弾薬は艦隊全体で共有し、撃沈によって減少しない
        self.ammo = {
            k: None if w.limit is None else w.limit * weapon_counts[k]
            for k, w in WEAPONS.items()
        }

        self.radar_logs = []
        self.radar_contacts: dict[tuple[int, int], RadarContact] = {}
        self.radar_last_scan = None
    def advance_radar_time(self):
        """プレイヤーの有効な行動が1回終わったら既存の探知情報を減衰させる。"""
        expired = []
        for p, contact in self.radar_contacts.items():
            contact.remaining -= 1
            if contact.remaining <= 0:
                expired.append(p)
        for p in expired:
            del self.radar_contacts[p]
        if not self.radar_contacts:
            self.radar_last_scan = None

    def record_radar_scan(self, cells, occupied, name):
        """既存情報の寿命を進めてから、今回の索敵結果を追加・上書きする。"""
        self.advance_radar_time()
        count = 0
        for p in cells:
            detected = p in occupied
            count += detected
            self.radar_contacts[p] = RadarContact(detected)
        self.radar_last_scan = (name, count)
        return count

    def occupied(self):
        return {p for ship in self.ships for p in ship.positions}

    def passive_sonar_contacts(self, enemy):
        """生存中の駆潜艇の近傍にいる敵潜水艦の船体マスだけを探知。"""
        sonar_area = set().union(*(ship.sonar_area(self.size) for ship in self.ships
                                   if isinstance(ship, SubmarineChaser)))
        return {p for ship in enemy.ships if ship.is_submarine() and ship.is_alive()
                for p in ship.positions if p in sonar_area}

    def can_place(self, ship, positions):
        return all(in_bounds(p, self.size) for p in positions) and not (positions & self.occupied())

    def place(self, ship, x, y, rotate=False):
        positions = ship.place(x, y, rotate)
        if not self.can_place(ship, positions):
            return False
        ship.positions = positions
        return True

    def random_place_all(self, rng):
        for ship in self.ships:
            for _ in range(1000):
                if self.place(ship, rng.randrange(self.size), rng.randrange(self.size), rng.choice((True, False))):
                    break
            else:
                raise RuntimeError('艦隊を配置できません。艦数や盤面を確認してください。')

    def attack(self, p, submarine_only=False):
        """(結果, 撃沈した艦)。爆雷は潜水艦以外に当たらず至近弾も発生しない。"""
        for ship in self.ships:
            if p in ship.positions and (not submarine_only or ship.is_submarine()):
                if p in ship.hits:
                    return 'repeat', None
                ship.hits.add(p)
                return ('sunk' if ship.is_sunk() else 'hit'), (ship if ship.is_sunk() else None)
        if submarine_only:
            return 'miss', None
        # 撃沈済み艦の残骸は既定では至近弾に反応しない。設定で切り替え可能。
        target_cells = {cell for ship in self.ships
                        if SUNK_SHIPS_COUNT_FOR_NEAR or not ship.is_sunk()
                        for cell in ship.positions}
        near = any((p[0] + dx, p[1] + dy) in target_cells for dx, dy in NEIGHBORS)
        return ('near' if near else 'miss'), None

    def has_offense(self):
        # 爆雷しかない編成では水上艦を攻撃できないため、通常魚雷を持つ艦が必要。
        return any(s.is_alive() and 'torpedo' in s.weapons for s in self.ships)

    def available(self):
        keys = set()  # レーダーも艦種に紐づく。空母・偵察機の生存中のみ使用可能
        for ship in self.ships:
            if ship.is_alive():
                keys.update(ship.weapons)
        return [key for key in WEAPONS if key in keys and
                (self.ammo[key] is None or self.ammo[key] > 0)]

    def use_ammo(self, key):
        if key not in self.available():
            return False
        if self.ammo[key] is not None:
            self.ammo[key] -= 1
        return True

    def all_sunk(self):
        return all(s.is_sunk() for s in self.ships)

    def defeated(self):
        # 攻撃能力がなくなった自艦隊は戦闘不能。
        return self.all_sunk() or not self.has_offense()

    def summary(self):
        counts = Counter(s.name for s in self.ships)
        sunk = Counter(s.name for s in self.ships if s.is_sunk())
        return ' / '.join(f'{name} {n}隻 (撃沈{sunk[name]})' for name, n in counts.items())


class CPU:
    def __init__(self, rng, size=SIZE):
        self.rng, self.size = rng, size
        self.tried = set()
        self.priority = deque()

    def choose_target(self):
        while self.priority:
            p = self.priority.popleft()
            if p not in self.tried and in_bounds(p, self.size):
                self.tried.add(p)
                return p
        remaining = [(x, y) for y in range(self.size) for x in range(self.size)
                     if (x, y) not in self.tried]
        if not remaining:
            return None
        p = self.rng.choice(remaining)
        self.tried.add(p)
        return p

    def feedback(self, p, result):
        if result in ('hit', 'near'):
            candidates = [(p[0] + dx, p[1] + dy) for dx, dy in NEIGHBORS]
            self.rng.shuffle(candidates)
            self.priority.extend(candidates)


DEPARTURE = r'''
                      |\
                 _____|_\________
         _______/_______________  \____
    ____/  _  _   _   _  _     \______\____
   /_________________________________________\
   \_________________________________________/
 ~~~~~~\_________________________________/~~~~~~~~
 ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
                  FLEET DEPARTURE
'''

SINKING = r'''
                 |\       *
         ________|_\___  ***
     ___/______________\_***___
  ~~~\____________________/~~~~~~~~~~~~~~~~
  ~~~~~\______________/~~~~~~~~~~~~~~~~~~~~
  ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
                 ENEMY SUNK!
'''
OWN_SINKING = SINKING.replace('ENEMY SUNK!', 'OUR SHIP SUNK!')

def animation(ascii_art, enabled=True):
    if enabled:
        print('\n' + ascii_art)
        time.sleep(0.45)


def parse_coord(raw, size=SIZE):
    s = raw.strip().replace(',', ' ').split()
    if len(s) != 2:
        return None
    try:
        x, y = map(int, s)
    except ValueError:
        return None
    p = (x - 1, y - 1)
    return p if in_bounds(p, size) else None


def ask_coord(prompt, size=SIZE):
    while True:
        s = input(prompt).strip().lower()
        if s == 'q':
            raise KeyboardInterrupt
        p = parse_coord(s, size)
        if p is not None:
            return p
        print(f'座標は「列 行」で入力してください（例: 3 5、1〜{size}）。qで終了。')


def board_lines(fleet, shots=None, own=False, radar_contacts=None):
    shots = shots or {}
    occupied = {p: ship.symbol for ship in fleet.ships for p in ship.positions}
    radar_contacts = radar_contacts or {}
    rows = ['    ' + ' '.join(str(i + 1) for i in range(fleet.size))]
    for y in range(fleet.size):
        tiles = []
        for x in range(fleet.size):
            p = x, y
            if p in shots:
                tiles.append({'hit': 'X', 'sunk': 'X', 'miss': 'o', 'near': '?', 'repeat': 'X', 'depth_miss': '~'}[shots[p]])
            elif own and p in occupied:
                tiles.append(occupied[p])
            elif p in radar_contacts:
                tiles.append('^' if radar_contacts[p].detected else '-')
            else:
                tiles.append('.')
        rows.append(f'{y + 1:>2}  ' + ' '.join(tiles))
    return rows


def show_boards(player, enemy, player_shots, cpu_shots, turn, reveal_enemy=False):
    sonar = player.passive_sonar_contacts(enemy)
    contacts = dict(player.radar_contacts)
    for p in sonar:
        contacts[p] = RadarContact(True)
    left = board_lines(enemy, player_shots, own=reveal_enemy,
                       radar_contacts=contacts)
    right = board_lines(player, cpu_shots, own=True)
    print(f'\n========== TURN {turn} / 魚雷ゲーム ==========')
    print('敵艦隊: ' + enemy.summary())
    print('自艦隊: ' + player.summary())
    print('     敵の海域（' + ('DEBUG: 艦影公開' if reveal_enemy else '配置は秘密') + '）         自艦隊（被弾状況）')
    for a, b in zip(left, right):
        print(f'{a:<26} {b}')
    print('表示: X 命中  o 外れ  ? 至近弾  ~ 爆雷反応なし  ^ 艦影反応  - 反応なし  . 未調査')
    if any(isinstance(s, SubmarineChaser) and s.is_alive() for s in player.ships):
        print(f'パッシブソナー: 周囲1マスの敵潜水艦を常時探知（反応 {len(sonar)}マス）')
    if player.radar_contacts:
        contact_counts = Counter(c.remaining for c in player.radar_contacts.values())
        time_info = ' / '.join(f'残り{n}行動:{count}マス' for n, count in sorted(contact_counts.items()))
        print(f'レーダー情報（探知位置を一時表示）: {time_info}')
        if player.radar_last_scan:
            name, count = player.radar_last_scan
            print(f'直近の索敵: {name} / 艦影反応 {count}マス')
    print('兵装: ' + ' / '.join(f'{WEAPONS[k].name}[{"∞" if player.ammo[k] is None else player.ammo[k]}]'
                                for k in player.available()))


def choose_fleet(size=SIZE):
    print('\n--- 艦隊編成 ---')
    print(f'艦種は全{len(SHIP_TYPES)}種類。{size}×{size}の海域に2〜3隻を選択できます。')
    print('同じ艦種を複数選んでもOKです（例: 2 2 5）。')
    for k, ctor in SHIP_TYPES.items():
        s = ctor()
        print(f' {k}: {s.name} ({s.width}x{s.height}) | {", ".join(WEAPONS[w].name for w in s.weapons)}')
    print('※空母・偵察機は攻撃能力なし。通常レーダーは両艦とも無制限です。')
    print('※駆潜艇は爆雷(2x2・無制限・対潜専用)＋船体周囲1マスのパッシブソナー。')
    print('※爆雷は潜水艦にのみ有効。通常魚雷を使える潜水艦が1隻以上必要です。')
    while True:
        s = input('番号を空白区切りで2〜3隻選択 (例: 1 4 6): ').strip()
        if s.lower() == 'q':
            raise KeyboardInterrupt
        values = s.split()
        if 2 <= len(values) <= SHIPS_PER_FLEET and all(v in SHIP_TYPES for v in values):
            ships = [SHIP_TYPES[v]() for v in values]
            if not any('torpedo' in ship.weapons for ship in ships):
                print('通常魚雷を使用できる潜水艦を1隻以上含めてください。')
                continue
            if try_place_all(Fleet(ships, size), random.Random(0)):
                return [SHIP_TYPES[v]() for v in values]
            print(f'この艦隊は{size}×{size}の海域に配置できません。別の編成を選んでください。')
            continue
        print(f'番号1〜{len(SHIP_TYPES)}の中から、2〜3隻を選んでください。')


def try_place_all(fleet, rng):
    """狭い海域でも重複せず全艦配置できるか探索（成功時は配置する）。"""
    if sum(ship.width * ship.height for ship in fleet.ships) > fleet.size ** 2:
        return False
    ships = sorted(fleet.ships, key=lambda ship: ship.width * ship.height, reverse=True)
    occupied = set()

    def place_next(index):
        if index == len(ships):
            return True
        ship = ships[index]
        candidates = []
        for rotated in (False, True):
            for y in range(fleet.size):
                for x in range(fleet.size):
                    cells = ship.place(x, y, rotated)
                    if all(in_bounds(p, fleet.size) for p in cells) and not (cells & occupied):
                        if cells not in candidates:
                            candidates.append(cells)
        rng.shuffle(candidates)
        for cells in candidates:
            ship.positions = cells
            occupied.update(cells)
            if place_next(index + 1):
                return True
            occupied.difference_update(cells)
            ship.positions = set()
        return False

    if place_next(0):
        return True
    for ship in fleet.ships:
        ship.positions.clear()
    return False


def place_player_fleet(fleet, rng):
    s = input('配置方法 [a: 自動 / m: 手動] (Enterで自動): ').strip().lower()
    if s != 'm':
        if not try_place_all(fleet, rng):
            raise RuntimeError('艦船を配置できません。編成を変更してください。')
        return
    for ship in fleet.ships:
        while True:
            print('\n'.join(board_lines(fleet, own=True)))
            print(f'{ship.name} ({ship.width}x{ship.height}) を配置')
            p = ask_coord('左上の座標「列 行」: ', fleet.size)
            rotate = input('90度回転しますか？ [y/N] ').strip().lower() == 'y'
            if fleet.place(ship, *p, rotate):
                break
            print('そこには配置できません（盤外または艦船が重複）。')


def offer_weapon(fleet):
    keys = fleet.available()
    print('\n兵装選択: ' + ' / '.join(f'{i + 1}:{WEAPONS[k].name}' for i, k in enumerate(keys)))
    while True:
        s = input('番号を入力（q終了）: ').strip().lower()
        if s == 'q':
            raise KeyboardInterrupt
        if s.isdigit() and 1 <= int(s) <= len(keys):
            return keys[int(s) - 1]
        print('表示された番号を選んでください。')


def perform_player_action(key, player, enemy, results, animations):
    weapon = WEAPONS[key]
    direction = None
    if key == 'directional_radar':
        # 中心座標ではなく、横／縦と行番号／列番号を選択する。
        # 例えば横3行なら「h → 3」、縦7列なら「v → 7」。
        while True:
            d = input('探索方向 [h: 横1行 / v: 縦1列]: ').strip().lower()
            if d in ('h', 'v'):
                direction = 'row' if d == 'h' else 'column'
                break
            if d == 'q':
                raise KeyboardInterrupt
            print('h または v を入力してください。')
        axis = '行' if direction == 'row' else '列'
        while True:
            value = input(f'探索する{axis}番号 [1〜{enemy.size}]: ').strip().lower()
            if value == 'q':
                raise KeyboardInterrupt
            if value.isdecimal() and 1 <= int(value) <= enemy.size:
                index = int(value) - 1
                center = (0, index) if direction == 'row' else (index, 0)
                break
            print(f'1〜{enemy.size}の{axis}番号を指定してください。')
    else:
        center = ask_coord('目標座標「列 行」: ', enemy.size)
    extra = None
    if key == 'double':
        extra = ask_coord('2発目の目標座標「列 行」: ', enemy.size)
    # 重複や盤外を除いた「実際に処理できるマス」を先に確認する
    targets = ([p for p in weapon.scan_cells(center, direction, enemy.size) if in_bounds(p, enemy.size)]
               if weapon.kind == 'scan' else
               [p for p in weapon.targets(center) + ([extra] if extra else []) if in_bounds(p, enemy.size)])
    targets = list(dict.fromkeys(targets))
    # 爆雷の空振りは水上艦への通常魚雷攻撃を妨げない。
    is_already_done = lambda p: p in results and (key == 'depth_charge' or results[p] != 'depth_miss')
    if weapon.kind == 'attack' and all(is_already_done(p) for p in targets):
        print('その範囲はすでに攻撃済み。弾薬を消費せず選び直せます。')
        return False
    if not player.use_ammo(key):
        print('この兵装は使用できません。')
        return False
    if weapon.kind == 'scan':
        count = player.record_radar_scan(targets, enemy.occupied(), weapon.name)
        print(f'索敵結果: {len(targets)}マスを調査。艦影反応 {count} マス。')
        player.radar_logs.append((key, center, count))
        print(f'艦影あり ^ / 反応なし - を表示（探索後の{RADAR_LIFETIME}行動まで有効）。')
        return True
    # 攻撃前の情報を使って座標を選べるよう、攻撃成立後に寿命を進める。
    player.advance_radar_time()
    for p in targets:
        label = f'({p[0] + 1},{p[1] + 1})'
        if is_already_done(p):
            print(f'{label}: 攻撃済みのためスキップ')
            continue
        outcome, sunk = enemy.attack(p, submarine_only=(key == 'depth_charge'))
        results[p] = 'depth_miss' if key == 'depth_charge' and outcome == 'miss' else outcome
        print(f'{label}: ' + {'hit': '命中！', 'sunk': '撃沈！', 'miss': '外れ', 'near': '至近弾！'}[outcome])
        if sunk:
            print('撃沈艦:', sunk.name)
            animation(SINKING, animations)
    return True


def cpu_turn(cpu, player, shots, animations):
    p = cpu.choose_target()
    if p is None:
        return
    outcome, sunk = player.attack(p)
    shots[p] = outcome
    cpu.feedback(p, outcome)
    print(f'敵の攻撃 ({p[0] + 1},{p[1] + 1}): ' +
          {'hit': '命中！', 'sunk': '撃沈！', 'miss': '外れ', 'near': '至近弾！'}[outcome])
    if sunk:
        print('こちらの', sunk.name, 'が撃沈されました！')
        animation(OWN_SINKING, animations)


def make_debug_enemy_fleet(size):
    """4〜6マスの固定敵艦配置。命中・至近弾・撃沈を再現しやすくする。"""
    if size == 4:
        ships = [AttackSubmarine(), StandardSubmarine(), Scout()]
        placements = [(0, 0), (2, 1), (3, 0)]
    elif size == 5:
        ships = [AttackSubmarine(), StandardSubmarine(), NuclearSubmarine()]
        placements = [(0, 0), (2, 1), (4, 0)]
    elif size == 6:
        ships = [AttackSubmarine(), StandardSubmarine(), Carrier()]
        placements = [(0, 0), (2, 1), (4, 0)]
    else:
        raise ValueError('デバッグ海域は4×4、5×5、6×6から選択します。')
    fleet = Fleet(ships, size)
    for ship, (x, y) in zip(ships, placements):
        if not fleet.place(ship, x, y):
            raise AssertionError('デバッグ用の固定配置が不正です')
    return fleet


def make_cpu_fleet(rng, size=SIZE):
    # 攻撃可能艦は必ず含める（プレイヤー側は空母だけの編成も許可）
    pool = [AttackSubmarine, StandardSubmarine, NuclearSubmarine, Carrier, Scout, SubmarineChaser]
    classes = [rng.choice(pool[:3]), rng.choice(pool), rng.choice(pool)]
    fleet = Fleet([c() for c in classes], size)
    fleet.random_place_all(rng)
    return fleet


def run_game(rng, animations=True, auto_demo=False, debug_size=None):
    if auto_demo:
        player = Fleet([AttackSubmarine(), StandardSubmarine(), Carrier()])
        player.random_place_all(rng)
    else:
        print('\n========== FLEET COMMAND / 魚雷ゲーム ==========')
        size = debug_size or SIZE
        if debug_size:
            print(f'【DEBUG {size}×{size}】敵の艦影を公開／固定配置／敵の反撃なし。')
            print('命中やレーダーの検証用です。通常モードとはルールが異なります。')
        else:
            print(f'{len(SHIP_TYPES)}種類の艦種から2〜3隻を選んで9x9の海域に配置。敵艦隊の編成は公開、位置は秘密です。')
        print('命中X / 外れo / 至近弾? （周囲8マスに未撃沈の艦影あり）')
        print('勝利条件: 敵の全艦撃沈。敵の戦闘艦が全滅すると反撃は停止します。')
        player = Fleet(choose_fleet(size), size)
        place_player_fleet(player, rng)
    enemy = make_debug_enemy_fleet(debug_size) if debug_size else make_cpu_fleet(rng)
    animation(DEPARTURE, animations)
    player_shots, cpu_shots = {}, {}
    cpu = CPU(rng, player.size)
    turn = 0
    if not player.has_offense():
        print('この艦隊には攻撃手段がありません。出撃しましたが戦闘不能で敗北です。')
        return 'lose'
    while True:
        turn += 1
        if auto_demo and turn > player.size * player.size * 3 + 10:
            raise RuntimeError('終了できないゲーム状態を検出しました')
        if not auto_demo:
            show_boards(player, enemy, player_shots, cpu_shots, turn, reveal_enemy=bool(debug_size))
        action_finished = False
        while not action_finished:
            if auto_demo:
                keys = [k for k in player.available() if WEAPONS[k].kind == 'attack']
                key = 'torpedo' if 'torpedo' in keys else (keys[0] if keys else None)
                if key is None:
                    break
                pool = [(x, y) for y in range(enemy.size) for x in range(enemy.size) if (x, y) not in player_shots]
                if not pool:
                    break
                center = rng.choice(pool)
                outcome, sunk = enemy.attack(center)
                player_shots[center] = outcome
                if sunk and animations:
                    animation(SINKING, True)
                action_finished = True
            else:
                key = offer_weapon(player)
                action_finished = perform_player_action(key, player, enemy, player_shots, animations)
        if enemy.all_sunk():
            print('\n*** VICTORY! 敵艦隊を全艦撃沈しました！ ***')
            return 'win'
        if player.defeated():
            print('\n*** DEFEAT! 自艦隊は戦闘不能です。 ***')
            return 'lose'
        if debug_size:
            print('【DEBUG】敵の反撃はスキップ。次の検証へ進みます。')
            continue
        if not auto_demo:
            input('Enterで敵の反撃へ進む...')
        if enemy.has_offense():
            cpu_turn(cpu, player, cpu_shots, animations and not auto_demo)
        elif not auto_demo:
            print('敵側の戦闘艦は全滅。残存する支援艦は反撃できません。')
        if player.defeated():
            print('\n*** DEFEAT! 自艦隊は戦闘不能です。 ***')
            return 'lose'


def main():
    parser = argparse.ArgumentParser(description='ASCII魚雷ゲーム (艦隊編成＋CPU戦)')
    parser.add_argument('--seed', type=int, default=None, help='乱数シード（動作確認用）')
    parser.add_argument('--no-animations', action='store_true', help='演出の待ち時間を省く')
    parser.add_argument('--demo', action='store_true', help='自動対戦で動作確認する')
    parser.add_argument('--debug', type=int, choices=(4, 5, 6), metavar='{4,5,6}',
                        help='検証モード: 小さな海域・敵の固定配置を公開・敵の反撃なし')
    args = parser.parse_args()
    if args.debug and args.demo:
        parser.error('--debug と --demo は同時に指定できません')
    rng = random.Random(args.seed)
    try:
        while True:
            outcome = run_game(rng, animations=not args.no_animations and not args.demo,
                               auto_demo=args.demo, debug_size=args.debug)
            if args.demo:
                print('DEMO RESULT:', outcome)
                break
            if input('\nもう一度遊びますか？ [y/N] ').strip().lower() != 'y':
                break
    except (KeyboardInterrupt, EOFError):
        print('\nゲームを終了しました。')


if __name__ == '__main__':
    main()
