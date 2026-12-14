#!/usr/bin/env python3
"""Breakout para terminal (curses).

Controles:
  ← / → o A / D   mover la paleta (o mueve el ratón)
  ESPACIO / clic  lanzar la bola / continuar
  P               pausa
  M               activar/silenciar sonido
  R               reiniciar
  ESC             menú
  Q               salir

Las 5 mejores puntuaciones (con iniciales) se guardan en ~/.breakout_scores.json.

En terminales con el "protocolo de teclado de kitty" (kitty, foot, WezTerm,
Ghostty...) la paleta se mueve de forma continua mientras mantienes la tecla.
En otras terminales se usa un modo compatible basado en la auto-repetición.
"""
import curses
import json
import math
import os
import random
import re
import sys
import time

SCORES_FILE = os.path.expanduser("~/.breakout_scores.json")
LEGACY_HS_FILE = os.path.expanduser("~/.breakout_highscore")   # formato antiguo
CFG_FILE = os.path.expanduser("~/.breakout_config.json")
TOP_N = 5
TICK = 1 / 40          # 40 FPS
BRICK_W, GAP = 5, 1
PAD_W, PAD_W_WIDE = 12, 22
WIDE_SECS, WIDE_MAX_SECS = 15, 30
PAD_V0, PAD_ACCEL, PAD_VMAX = 0.9, 0.08, 2.0   # columnas por tick
MIN_W, MIN_H = 50, 20
MAX_LIVES = 5

POWERUPS = {            # tipo: (texto, color)
    "W": ("[W]", 4),    # paleta ancha
    "L": ("[♥]", 1),    # vida extra
    "S": ("[S]", 3),    # bola lenta
}


def _ordenar(scores):
    return sorted(scores, key=lambda e: e.get("puntos", 0), reverse=True)[:TOP_N]


def load_scores():
    """Top 5 de ~/.breakout_scores.json (importa el récord del formato antiguo)."""
    try:
        with open(SCORES_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return _ordenar([e for e in data if isinstance(e, dict)])
    except (OSError, ValueError):
        pass
    try:
        with open(LEGACY_HS_FILE) as f:
            old = int(f.read().strip() or 0)
        if old > 0:
            return [{"nombre": "---", "puntos": old, "nivel": 0}]
    except (OSError, ValueError):
        pass
    return []


def save_scores(scores):
    scores = _ordenar(scores)
    try:
        with open(SCORES_FILE, "w", encoding="utf-8") as f:
            json.dump(scores, f, indent=2, ensure_ascii=False)
    except OSError:
        pass
    return scores


def qualifies(points, scores):
    return points > 0 and (len(scores) < TOP_N or points > scores[-1].get("puntos", 0))


def load_cfg():
    try:
        with open(CFG_FILE) as f:
            return {"sound": True, **json.load(f)}
    except (OSError, ValueError):
        return {"sound": True}


def save_cfg(cfg):
    try:
        with open(CFG_FILE, "w") as f:
            json.dump(cfg, f)
    except OSError:
        pass


def put(win, y, x, text, attr=0):
    """addstr que no revienta si el texto se sale de la pantalla."""
    try:
        win.addstr(y, x, text, attr)
    except curses.error:
        pass


# ---------------------------------------------------------------- entrada
PRESS, REPEAT, RELEASE = 1, 2, 3
CSI_RE = re.compile(r"\x1b\[([0-9:;<=>?]*)([A-Za-z~])")
SS3_RE = re.compile(r"\x1bO([A-Za-z])")
PARTIAL_RE = re.compile(r"\x1b[\[O][0-9:;<=>?]*\Z")
ARROWS = {"A": "up", "B": "down", "C": "right", "D": "left"}
SPECIAL = {27: "esc", 13: "enter", 10: "enter", 32: "space", 9: "tab",
           127: "backspace", 57414: "enter",
           57417: "left", 57418: "right", 57419: "up", 57420: "down"}
DIRS = {"left": "left", "a": "left", "right": "right", "d": "right"}


class Input:
    """Lee teclado y ratón en bruto e interpreta las secuencias de escape.

    Si la terminal soporta el protocolo de teclado de kitty, recibimos
    eventos de presionar / repetir / SOLTAR, lo que permite un movimiento
    continuo y fluido mientras se mantiene una tecla.
    """

    def __init__(self, scr):
        self.scr = scr
        self.buf = ""
        self.kitty = False
        self.pending_esc = False

    @staticmethod
    def write(seq):
        sys.stdout.write(seq)
        sys.stdout.flush()

    def setup(self):
        self.scr.keypad(False)       # interpretamos las secuencias nosotros
        # Pregunta: ¿soportas el protocolo de kitty? (+ DA1 como "fin")
        self.write("\x1b[?u\x1b[c")
        deadline = time.monotonic() + 0.5
        done = False
        while not done and time.monotonic() < deadline:
            for ev in self.read():
                if ev[0] == "kitty":
                    self.kitty = True
                elif ev[0] == "da":
                    done = True
            time.sleep(0.01)
        if self.kitty:
            # 1 = desambiguar, 2 = tipos de evento (soltar), 8 = todas las teclas
            self.write("\x1b[>11u")
        # Ratón: movimiento + formato SGR; eventos de foco
        self.write("\x1b[?1003h\x1b[?1006h\x1b[?1004h")

    def restore(self):
        if self.kitty:
            self.write("\x1b[<u")
        self.write("\x1b[?1003l\x1b[?1006l\x1b[?1004l")

    def read(self):
        events = []
        while True:
            c = self.scr.getch()
            if c == -1:
                break
            if c == curses.KEY_RESIZE:
                events.append(("resize",))
            elif 0 <= c < 256:
                self.buf += chr(c)
        return events + self.parse()

    def parse(self):
        events, buf, i = [], self.buf, 0
        lone_esc = False
        while i < len(buf):
            ch = buf[i]
            if ch == "\x1b":
                if i + 1 == len(buf):
                    # ESC solo: esperamos un frame por si llega el resto
                    if self.pending_esc:
                        events.append(("key", "esc", PRESS, 1))
                        i += 1
                    else:
                        lone_esc = True
                    break
                m = CSI_RE.match(buf, i) or SS3_RE.match(buf, i)
                if m:
                    events.extend(self.decode(m))
                    i = m.end()
                    continue
                if PARTIAL_RE.match(buf, i):
                    break            # secuencia aún incompleta
                events.append(("key", "esc", PRESS, 1))
                i += 1
                continue
            i += 1
            if ch in "\r\n":
                events.append(("key", "enter", PRESS, 1))
            elif ch == " ":
                events.append(("key", "space", PRESS, 1))
            elif ch in "\x7f\x08":
                events.append(("key", "backspace", PRESS, 1))
            elif ch == "\x03":
                events.append(("key", "ctrl-c", PRESS, 1))
            elif ch.isprintable() and ord(ch) < 128:
                events.append(("key", ch.lower(), PRESS, 1))
        self.pending_esc = lone_esc
        self.buf = buf[i:]
        return events

    @staticmethod
    def decode(m):
        try:
            if m.re is SS3_RE:
                name = ARROWS.get(m.group(1))
                return [("key", name, PRESS, 1)] if name else []
            params, final = m.group(1), m.group(2)
            if params.startswith("<") and final in "Mm":          # ratón SGR
                b, x, y = (int(v) for v in params[1:].split(";")[:3])
                return [("mouse", b, x - 1, y - 1, final == "M")]
            if params.startswith("?"):
                return ([("kitty",)] if final == "u" else
                        [("da",)] if final == "c" else [])
            if not params and final in "IO":
                return [("focus", final == "I")]
            fields = params.split(";")
            mods, etype = 1, PRESS
            if len(fields) > 1 and fields[1]:
                sub = fields[1].split(":")
                mods = int(sub[0] or 1)
                if len(sub) > 1 and sub[1]:
                    etype = int(sub[1])
            if final == "u":
                code = int(fields[0].split(":")[0] or 0)
                name = SPECIAL.get(code)
                if name is None and 32 < code < 57344:
                    name = chr(code).lower()
            else:
                name = ARROWS.get(final)
            if name is None:
                return []
            if name == "c" and (mods - 1) & 4:
                name = "ctrl-c"
            return [("key", name, etype, mods)]
        except ValueError:
            return []


class Game:
    def __init__(self, scr, inp=None):
        self.scr = scr
        self.inp = inp or Input(scr)
        self.h, self.w = scr.getmaxyx()
        self.scores = load_scores()
        self.hs = self.scores[0]["puntos"] if self.scores else 0
        self.cfg = load_cfg()
        self.new_record = False
        self.name, self.after_name = "", None
        self.last_rank = None
        self.last_beep = 0.0
        self.msg, self.msg_ticks = "", 0
        self.menu_idx = 0
        self.held = set()                          # direcciones mantenidas
        self.hold_until = {"left": 0.0, "right": 0.0}
        self.pad_dir, self.pad_v = 0, 0.0
        self.reset()
        self.state = "menu"

    # ------------------------------------------------------------ sonido
    def beep(self):
        """Pitido de la terminal (con límite para no saturar)."""
        now = time.monotonic()
        if self.cfg["sound"] and now - self.last_beep > 0.08:
            self.last_beep = now
            curses.beep()

    def toggle_sound(self):
        self.cfg["sound"] = not self.cfg["sound"]
        save_cfg(self.cfg)
        self.flash("SONIDO: " + ("ACTIVADO" if self.cfg["sound"] else "SILENCIADO"))
        self.beep()

    def flash(self, text, secs=1.5):
        self.msg, self.msg_ticks = text, int(secs / TICK)

    # ------------------------------------------------------------ estado
    @property
    def pad_row(self):
        return self.h - 2

    def reset(self):
        self.score, self.lives, self.level = 0, 3, 1
        self.new_record = False
        self.score_saved = False
        self.last_rank = None
        self.hs = self.scores[0]["puntos"] if self.scores else 0
        self.new_level()

    def new_level(self):
        self.build_bricks()
        self.pad_w = PAD_W
        self.pad_x = self.w // 2 - self.pad_w // 2
        self.wide_ticks = 0
        self.speed = min(0.45 + 0.06 * (self.level - 1), 0.9)
        self.serve()

    def serve(self):
        # La paleta ancha se conserva aunque pierdas una vida
        self.state = "serve"
        self.powerups = []
        self.vx = self.vy = 0.0
        self.stick_ball()

    def stick_ball(self):
        self.bx = self.pad_x + self.pad_w / 2
        self.by = self.pad_row - 1 + 0.5

    def build_bricks(self):
        rows = min(3 + self.level, 8)
        cols = (self.w - 2 + GAP) // (BRICK_W + GAP)
        margin = (self.w - (cols * (BRICK_W + GAP) - GAP)) // 2
        self.bricks = {}   # (y, x0) -> hp
        self.cells = {}    # (y, x)  -> (y, x0)
        for r in range(rows):
            y = 3 + r
            for c in range(cols):
                if self.level >= 3 and random.random() < 0.08:
                    continue  # huecos en niveles altos
                x0 = margin + c * (BRICK_W + GAP)
                hp = 1 + (r < self.level - 1) + (r < self.level - 3)
                self.bricks[(y, x0)] = min(hp, 3)
                for i in range(BRICK_W):
                    self.cells[(y, x0 + i)] = (y, x0)

    def set_pad_width(self, new_w):
        center = self.pad_x + self.pad_w / 2
        self.pad_w = new_w
        self.pad_x = int(center - new_w / 2)
        self.clamp_pad()

    def clamp_pad(self):
        self.pad_x = max(1, min(self.pad_x, self.w - 1 - self.pad_w))

    def set_speed(self, speed):
        """Cambia la rapidez manteniendo la dirección de la bola."""
        self.speed = speed
        if self.vy:
            k = speed / abs(self.vy)
            self.vx *= k
            self.vy *= k

    # ------------------------------------------------------------ entrada
    MENU = ("Jugar", "Récords", "Sonido", "Salir")

    def menu_action(self, name):
        """Teclas del menú principal. Devuelve False para salir del juego."""
        choice = self.MENU[self.menu_idx]
        if name in ("up", "w"):
            self.menu_idx = (self.menu_idx - 1) % len(self.MENU)
        elif name in ("down", "s"):
            self.menu_idx = (self.menu_idx + 1) % len(self.MENU)
        elif name in ("left", "right", "a", "d"):
            if choice == "Sonido":
                self.toggle_sound()
        elif name in ("space", "enter"):
            if choice == "Jugar":
                self.reset()
            elif choice == "Récords":
                self.state = "scores"
            elif choice == "Sonido":
                self.toggle_sound()
            else:
                return False
        elif name in ("q", "esc"):
            return False
        return True

    # ------------------------------------------------------------ récords
    def finish(self, then):
        """Si la puntuación entra en el top 5, pide iniciales antes de `then`
        ("gameover", "menu" o "quit"). Devuelve True si se pidieron."""
        if not self.score_saved and qualifies(self.score, self.scores):
            self.state, self.name, self.after_name = "initials", "", then
            self.held.clear()
            return True
        return False

    def save_entry(self):
        entry = {"nombre": self.name, "puntos": self.score, "nivel": self.level,
                 "fecha": time.strftime("%Y-%m-%d")}
        self.scores = save_scores(self.scores + [entry])
        self.last_rank = next((i for i, e in enumerate(self.scores) if e is entry), None)
        self.hs = self.scores[0]["puntos"]
        self.score_saved = True

    def initials_action(self, name):
        if name == "enter" and self.name or name == "esc":
            if name == "enter":
                self.save_entry()
            else:
                self.score_saved = True          # ESC: no guardar
            if self.after_name == "quit":
                return False
            self.state = self.after_name
        elif name == "backspace":
            self.name = self.name[:-1]
        elif len(name) == 1 and name.isalnum() and len(self.name) < 3:
            self.name += name.upper()
        return True

    def action(self, name):
        """Acciones del juego (no incluye el movimiento continuo)."""
        if self.state == "menu":
            return self.menu_action(name)
        if self.state == "initials":
            return self.initials_action(name)
        if self.state == "scores":
            if name in ("space", "enter", "esc", "q"):
                self.state = "menu"
            return True
        if name == "q":
            return self.finish("quit")
        if name == "m":
            self.toggle_sound()
        elif name == "esc":
            if not self.finish("menu"):
                self.state = "menu"
            self.held.clear()
        elif name == "r":
            self.reset()
        elif name == "p" and self.state in ("play", "paused"):
            self.state = "paused" if self.state == "play" else "play"
        elif name in ("space", "enter"):
            if self.state == "serve":
                self.state = "play"
                self.vx = random.choice((-1, 1)) * self.speed * 0.8
                self.vy = -self.speed
            elif self.state == "levelup":
                self.new_level()
            elif self.state == "gameover":
                self.reset()
        return True

    def on_dir(self, d, etype):
        """Registra si una dirección está 'mantenida'."""
        if etype == RELEASE:
            self.held.discard(d)
            return
        if self.inp.kitty:
            self.held.add(d)
            return
        # Modo compatible: sin eventos de soltar; la tecla se considera
        # mantenida mientras sigan llegando repeticiones.
        now = time.monotonic()
        other = "right" if d == "left" else "left"
        self.hold_until[other] = 0.0
        self.hold_until[d] = now + 0.1
        self.held.discard(other)

    def on_mouse(self, b, x, y, pressed):
        if b & 64:                       # rueda: ignorar
            return
        motion = bool(b & 32)
        if self.state in ("play", "serve") and (motion or pressed):
            self.pad_x = x - self.pad_w / 2
            self.clamp_pad()
        if pressed and not motion and (b & 3) == 0:   # clic izquierdo
            if self.state == "menu":
                for i in range(len(self.MENU)):
                    if y == self.h // 2 - 1 + i * 2:
                        self.menu_idx = i
                        return self.menu_action("enter")
                return True
            return self.action("space")
        return True

    def on_resize(self):
        try:
            rows, cols = os.get_terminal_size()
            curses.resizeterm(rows, cols)
        except (OSError, curses.error):
            pass
        self.h, self.w = self.scr.getmaxyx()
        self.clamp_pad()

    def handle_input(self):
        for ev in self.inp.read():
            kind = ev[0]
            if kind == "resize":
                self.on_resize()
            elif kind == "focus":
                if not ev[1]:
                    self.held.clear()    # al perder el foco, soltar todo
            elif kind == "mouse":
                if not self.on_mouse(*ev[1:]):
                    return False
            elif kind == "key":
                _, name, etype, _mods = ev
                if name == "ctrl-c":
                    return False
                if name in DIRS and self.state not in ("menu", "initials", "scores"):
                    self.on_dir(DIRS[name], etype)
                    continue
                if etype == RELEASE:
                    continue
                if etype == REPEAT and name not in ("up", "down", "w", "s"):
                    continue
                if not self.action(name):
                    return False
        return True

    def move_paddle(self):
        """Movimiento continuo con aceleración mientras se mantiene la tecla."""
        if self.inp.kitty:
            left, right = "left" in self.held, "right" in self.held
        else:
            now = time.monotonic()
            left = now < self.hold_until["left"]
            right = now < self.hold_until["right"]
        d = int(right) - int(left)
        if not d or self.state not in ("play", "serve"):
            self.pad_dir, self.pad_v = 0, 0.0
            return
        if d != self.pad_dir:
            self.pad_dir, self.pad_v = d, PAD_V0
        else:
            self.pad_v = min(self.pad_v + PAD_ACCEL, PAD_VMAX)
        self.pad_x += d * self.pad_v
        self.clamp_pad()

    # ------------------------------------------------------------ lógica
    def update(self):
        if self.msg_ticks:
            self.msg_ticks -= 1
        self.move_paddle()
        if self.state == "serve":
            self.stick_ball()
            return
        if self.state != "play":
            return

        if self.wide_ticks:
            self.wide_ticks -= 1
            if not self.wide_ticks:
                self.set_pad_width(PAD_W)
                self.flash("Paleta normal")

        # Sub-pasos para que la bola nunca atraviese ladrillos ni la paleta
        steps = max(1, math.ceil(max(abs(self.vx), abs(self.vy)) / 0.5))
        for _ in range(steps):
            if self.move_ball(self.vx / steps, self.vy / steps):
                break

        self.update_powerups()

    def move_ball(self, sx, sy):
        """Mueve la bola un sub-paso. Devuelve True si hubo un rebote/evento."""
        nx, ny = self.bx + sx, self.by + sy

        # Paredes
        if nx < 1:
            nx, self.vx = 2 - nx, abs(self.vx)
        elif nx >= self.w - 1:
            nx, self.vx = 2 * (self.w - 1) - nx - 0.01, -abs(self.vx)
        if ny < 2:
            ny, self.vy = 4 - ny, abs(self.vy)

        # Paleta
        if self.vy > 0 and int(self.by) < self.pad_row <= int(ny):
            if self.pad_x - 1 <= int(nx) <= self.pad_x + self.pad_w:
                offset = (nx - (self.pad_x + self.pad_w / 2)) / (self.pad_w / 2)
                offset = max(-1.0, min(1.0, offset))
                if abs(offset) < 0.05:
                    offset = random.choice((-0.15, 0.15))
                self.vx = offset * self.speed * 1.8
                self.vy = -self.speed
                self.bx, self.by = nx, self.pad_row - 0.5
                return True

        # Bola perdida
        if ny >= self.h - 1:
            self.lose_life()
            return True

        # Ladrillos
        key = self.cells.get((int(ny), int(nx)))
        if key:
            if (int(ny), int(self.bx)) in self.cells:
                self.vy = -self.vy          # golpe por arriba/abajo
            elif (int(self.by), int(nx)) in self.cells:
                self.vx = -self.vx          # golpe lateral
            else:
                self.vx, self.vy = -self.vx, -self.vy  # esquina
            self.hit_brick(key)
            return True

        self.bx, self.by = nx, ny
        return False

    def hit_brick(self, key):
        self.beep()
        hp = self.bricks[key] - 1
        self.score += 10 * self.level
        if hp > 0:
            self.bricks[key] = hp
            return
        del self.bricks[key]
        y, x0 = key
        for i in range(BRICK_W):
            self.cells.pop((y, x0 + i), None)
        self.set_speed(min(self.speed + 0.004, 1.1))
        if random.random() < 0.12:
            self.powerups.append([float(y), x0 + 1, random.choice("WWLSS")])
        if not self.bricks:
            self.score += 100 * self.level
            self.lives = min(self.lives + 1, MAX_LIVES)
            self.level += 1
            self.state = "levelup"
            self.beep()
        self.check_record()

    def update_powerups(self):
        for p in self.powerups[:]:
            p[0] += 0.25
            y, x, kind = int(p[0]), p[1], p[2]
            # Se atrapa al tocar la paleta (fila de la paleta o justo encima)
            touching = self.pad_row - 1 <= y <= self.pad_row
            if touching and x + 2 >= self.pad_x and x <= self.pad_x + self.pad_w - 1:
                self.apply_powerup(kind)
                self.powerups.remove(p)
            elif y >= self.h - 1:
                self.powerups.remove(p)

    def apply_powerup(self, kind):
        self.score += 25
        if kind == "W":
            self.set_pad_width(PAD_W_WIDE)
            # Si ya estaba ancha, suma tiempo (hasta un máximo)
            self.wide_ticks = min(self.wide_ticks + int(WIDE_SECS / TICK),
                                  int(WIDE_MAX_SECS / TICK))
            self.flash("¡PALETA ANCHA!")
        elif kind == "L":
            self.lives = min(self.lives + 1, MAX_LIVES)
            self.flash("¡VIDA EXTRA!")
        elif kind == "S":
            self.set_speed(max(0.35, self.speed * 0.7))
            self.flash("BOLA LENTA")
        self.beep()
        self.check_record()

    def lose_life(self):
        self.lives -= 1
        self.beep()
        if self.lives <= 0:
            self.state = "gameover"
            self.check_record()
            self.finish("gameover")
        else:
            self.flash("¡BOLA PERDIDA!")
            self.serve()

    def check_record(self):
        """Actualiza el récord mostrado en el HUD (se guarda al terminar)."""
        if self.score > self.hs:
            self.hs = self.score
            self.new_record = True

    # ------------------------------------------------------------ dibujo
    def draw(self):
        s, h, w = self.scr, self.h, self.w
        s.erase()

        if self.state == "menu":
            self.draw_menu()
            s.refresh()
            return
        if self.state == "scores":
            self.draw_scores()
            s.refresh()
            return
        if self.state in ("gameover", "initials"):
            self.draw_final()
            s.refresh()
            return

        hud = (f" PUNTOS {self.score:>6}   RÉCORD {self.hs:>6}   "
               f"NIVEL {self.level}   VIDAS ")
        put(s, 0, 0, hud, curses.A_BOLD)
        put(s, 0, len(hud), "♥" * self.lives, curses.color_pair(1) | curses.A_BOLD)
        snd = " ♪ ON " if self.cfg["sound"] else " MUTE "
        put(s, 0, w - len(snd) - 1, snd,
            curses.color_pair(3) if self.cfg["sound"] else curses.A_DIM)
        if self.wide_ticks:
            put(s, 0, w - 22, f"ANCHA {self.wide_ticks * TICK:4.1f}s",
                curses.color_pair(5) | curses.A_BOLD)

        # Marco
        put(s, 1, 0, "┌" + "─" * (w - 2) + "┐", curses.A_DIM)
        for y in range(2, h - 1):
            put(s, y, 0, "│", curses.A_DIM)
            put(s, y, w - 1, "│", curses.A_DIM)

        # Ladrillos
        for (y, x0), hp in self.bricks.items():
            if hp == 3:
                put(s, y, x0, "▓" * BRICK_W, curses.color_pair(5) | curses.A_BOLD)
            elif hp == 2:
                put(s, y, x0, "▓" * BRICK_W, curses.color_pair(7) | curses.A_BOLD)
            else:
                put(s, y, x0, "█" * BRICK_W, curses.color_pair(1 + (y - 3) % 6))

        # Paleta (ancha = magenta y con bordes; parpadea los últimos 3 s)
        px = int(round(self.pad_x))
        if self.wide_ticks:
            ending = self.wide_ticks < 3 / TICK and (self.wide_ticks // 5) % 2
            attr = curses.color_pair(4 if ending else 5) | curses.A_BOLD
            put(s, self.pad_row, px, "◀" + "▀" * (self.pad_w - 2) + "▶", attr)
        else:
            put(s, self.pad_row, px, "▀" * self.pad_w,
                curses.color_pair(4) | curses.A_BOLD)

        # Power-ups (encima de la paleta, para que siempre se vean)
        for y, x, kind in self.powerups:
            text, color = POWERUPS[kind]
            put(s, int(y), x, text, curses.color_pair(color) | curses.A_BOLD)

        if self.state != "gameover":
            put(s, int(self.by), int(self.bx), "●", curses.A_BOLD)

        # Mensajes
        if self.msg_ticks and self.state in ("play", "serve"):
            self.center(h // 2 + 1, f" {self.msg} ", curses.color_pair(2) | curses.A_BOLD)
        if self.state == "serve":
            self.center(h // 2 + 3, "ESPACIO o clic para lanzar", curses.A_BOLD)
            self.center(h // 2 + 4, "←/→ A/D o ratón mover · P pausa · M sonido · ESC menú · Q salir", curses.A_DIM)
        elif self.state == "paused":
            self.center(h // 2 + 3, "‖ PAUSA ‖  (P para continuar)", curses.A_BOLD | curses.A_REVERSE)
            self.center(h // 2 + 4, "M sonido · R reiniciar · ESC menú", curses.A_DIM)
        elif self.state == "levelup":
            self.center(h // 2 + 3, f"¡NIVEL COMPLETADO!  +1 vida", curses.color_pair(3) | curses.A_BOLD)
            self.center(h // 2 + 4, f"ESPACIO para ir al nivel {self.level}", curses.A_BOLD)

        s.refresh()

    def draw_table(self, y, highlight=None):
        """Dibuja el top 5 a partir de la fila y."""
        self.center(y, "★  TOP 5 RÉCORDS  ★", curses.color_pair(2) | curses.A_BOLD)
        self.center(y + 1, "─" * 28, curses.A_DIM)
        if not self.scores:
            self.center(y + 3, "Sin récords aún", curses.A_DIM)
            return
        for i in range(TOP_N):
            if i < len(self.scores):
                e = self.scores[i]
                nivel = e.get("nivel", 0)
                line = (f"{i + 1}. {str(e.get('nombre', '---'))[:3]:<3}  "
                        f"{e.get('puntos', 0):>7}  niv {nivel if nivel else '-':>2}")
            else:
                line = f"{i + 1}. ---  {'':>7}        "
            attr = (curses.A_BOLD | curses.A_REVERSE | curses.color_pair(3) if i == highlight
                    else curses.A_BOLD if i < len(self.scores) else curses.A_DIM)
            self.center(y + 2 + i, line, attr)

    def draw_scores(self):
        h = self.h
        self.draw_table(h // 2 - 5)
        self.center(h // 2 + 4, "ESPACIO / ESC volver", curses.A_DIM)

    def draw_final(self):
        h = self.h
        self.center(h // 2 - 8, "  G A M E   O V E R  ",
                    curses.color_pair(1) | curses.A_BOLD | curses.A_REVERSE)
        self.center(h // 2 - 6, f"Puntuación final: {self.score}   Nivel: {self.level}",
                    curses.A_BOLD)
        if self.state == "initials":
            preview = self.scores + [{"nombre": (self.name or "").ljust(3, "_"),
                                      "puntos": self.score, "nivel": self.level, "_yo": 1}]
            preview = _ordenar(preview)
            rank = next(i for i, e in enumerate(preview) if e.get("_yo"))
            real, self.scores = self.scores, preview
            self.draw_table(h // 2 - 4, highlight=rank)
            self.scores = real
            self.center(h // 2 + 4, "★ ¡NUEVO RÉCORD! Escribe tus iniciales ★",
                        curses.color_pair(2) | curses.A_BOLD)
            slots = "  ".join(self.name[i] if i < len(self.name) else "_" for i in range(3))
            self.center(h // 2 + 6, f"[ {slots} ]", curses.A_BOLD | curses.A_REVERSE)
            self.center(h // 2 + 8, "ENTER aceptar · ⌫ borrar · ESC no guardar", curses.A_DIM)
        else:
            self.draw_table(h // 2 - 4, highlight=self.last_rank)
            if self.last_rank == 0:
                self.center(h // 2 + 4, "★ ¡NUEVO RÉCORD ABSOLUTO! ★",
                            curses.color_pair(2) | curses.A_BOLD)
            self.center(h // 2 + 7, "ESPACIO jugar de nuevo · ESC menú · Q salir", curses.A_DIM)

    def draw_menu(self):
        h = self.h
        title = ["╔═══════════════════════╗",
                 "║   B R E A K O U T     ║",
                 "╚═══════════════════════╝"]
        for i, line in enumerate(title):
            self.center(h // 2 - 8 + i, line, curses.color_pair(2) | curses.A_BOLD)
        if self.scores:
            top = self.scores[0]
            self.center(h // 2 - 4, f"Récord: {top.get('puntos', 0)}  ({top.get('nombre', '---')})",
                        curses.A_DIM)
        else:
            self.center(h // 2 - 4, "Récord: —", curses.A_DIM)

        for i, item in enumerate(self.MENU):
            label = item
            if item == "Sonido":
                label = "Sonido: " + ("◀ ACTIVADO ▶" if self.cfg["sound"] else "◀ SILENCIO ▶")
            attr = curses.A_BOLD | curses.A_REVERSE if i == self.menu_idx else 0
            self.center(h // 2 - 1 + i * 2, f"  {label}  ", attr)

        self.center(h // 2 + 6, "↑/↓ elegir · ENTER/ESPACIO aceptar · ←/→ cambiar sonido",
                    curses.A_DIM)
        self.center(h // 2 + 7, "En el juego: M activa/silencia el sonido", curses.A_DIM)
        mode = ("Teclado: continuo (protocolo kitty) ✓" if self.inp.kitty
                else "Teclado: modo compatible (auto-repetición)")
        self.center(h // 2 + 9, mode, curses.color_pair(3) if self.inp.kitty else curses.A_DIM)

    def center(self, y, text, attr=0):
        put(self.scr, y, max(1, (self.w - len(text)) // 2), text, attr)


def main(stdscr):
    curses.curs_set(0)
    stdscr.nodelay(True)
    curses.start_color()
    try:
        curses.use_default_colors()
        bg = -1
    except curses.error:
        bg = curses.COLOR_BLACK
    colors = [curses.COLOR_RED, curses.COLOR_YELLOW, curses.COLOR_GREEN,
              curses.COLOR_CYAN, curses.COLOR_MAGENTA, curses.COLOR_BLUE,
              curses.COLOR_WHITE]
    for i, c in enumerate(colors, 1):
        curses.init_pair(i, c, bg)

    h, w = stdscr.getmaxyx()
    if w < MIN_W or h < MIN_H:
        stdscr.nodelay(False)
        put(stdscr, 0, 0, f"La terminal es muy pequeña ({w}x{h}). "
                          f"Mínimo {MIN_W}x{MIN_H}. Pulsa una tecla.")
        stdscr.getch()
        return

    stdscr.refresh()
    inp = Input(stdscr)
    try:
        inp.setup()
        game = Game(stdscr, inp)
        next_frame = time.perf_counter()
        while game.handle_input():
            game.update()
            game.draw()
            next_frame += TICK
            delay = next_frame - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            else:
                next_frame = time.perf_counter()
    finally:
        inp.restore()


if __name__ == "__main__":
    os.environ.setdefault("ESCDELAY", "25")  # ESC responde al instante
    curses.wrapper(main)
