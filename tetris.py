#!/usr/bin/env python3
"""TETRIS CLI - Tetris para terminal con curses.

Características:
  * Rotación SRS con wall kicks (ambos sentidos)
  * Generador "7-bag" (sin rachas injustas de piezas)
  * Pieza fantasma, pieza guardada (hold) y cola de 3 siguientes
  * Lock delay (0.5 s, hasta 15 reinicios) para poder deslizar piezas
  * Puntuación moderna: T-Spins, combos y back-to-back
  * Animación al limpiar líneas, selector de nivel inicial y reinicio rápido
"""
import curses
import json
import os
import random
import time

ARCHIVO_SCORES = os.path.expanduser("~/.tetris_scores.json")

ANCHO = 10
ALTO = 20

LOCK_DELAY = 0.5
MAX_RESETS_LOCK = 15
DURACION_ANIM_LINEAS = 0.30
DURACION_MENSAJE = 1.6
FPS = 60

# Piezas en su caja SRS (orientación de aparición). El número es el color.
FORMAS = {
    "I": [[0, 0, 0, 0],
          [1, 1, 1, 1],
          [0, 0, 0, 0],
          [0, 0, 0, 0]],
    "O": [[2, 2],
          [2, 2]],
    "T": [[0, 3, 0],
          [3, 3, 3],
          [0, 0, 0]],
    "S": [[0, 4, 4],
          [4, 4, 0],
          [0, 0, 0]],
    "Z": [[5, 5, 0],
          [0, 5, 5],
          [0, 0, 0]],
    "J": [[6, 0, 0],
          [6, 6, 6],
          [0, 0, 0]],
    "L": [[0, 0, 7],
          [7, 7, 7],
          [0, 0, 0]],
}


def rotar_matriz(m):
    """Rota una matriz cuadrada 90° en sentido horario."""
    return [list(fila) for fila in zip(*m[::-1])]


def generar_rotaciones(forma):
    rots = [forma]
    for _ in range(3):
        rots.append(rotar_matriz(rots[-1]))
    return rots


ROTACIONES = {nombre: generar_rotaciones(f) for nombre, f in FORMAS.items()}

# Tablas de wall kicks SRS en coordenadas (dx, dy) con y hacia ABAJO.
_KICKS_JLSTZ = {
    (0, 1): [(0, 0), (-1, 0), (-1, -1), (0, 2), (-1, 2)],
    (1, 0): [(0, 0), (1, 0), (1, 1), (0, -2), (1, -2)],
    (1, 2): [(0, 0), (1, 0), (1, 1), (0, -2), (1, -2)],
    (2, 1): [(0, 0), (-1, 0), (-1, -1), (0, 2), (-1, 2)],
    (2, 3): [(0, 0), (1, 0), (1, -1), (0, 2), (1, 2)],
    (3, 2): [(0, 0), (-1, 0), (-1, 1), (0, -2), (-1, -2)],
    (3, 0): [(0, 0), (-1, 0), (-1, 1), (0, -2), (-1, -2)],
    (0, 3): [(0, 0), (1, 0), (1, -1), (0, 2), (1, 2)],
}
_KICKS_I = {
    (0, 1): [(0, 0), (-2, 0), (1, 0), (-2, 1), (1, -2)],
    (1, 0): [(0, 0), (2, 0), (-1, 0), (2, -1), (-1, 2)],
    (1, 2): [(0, 0), (-1, 0), (2, 0), (-1, -2), (2, 1)],
    (2, 1): [(0, 0), (1, 0), (-2, 0), (1, 2), (-2, -1)],
    (2, 3): [(0, 0), (2, 0), (-1, 0), (2, -1), (-1, 2)],
    (3, 2): [(0, 0), (-2, 0), (1, 0), (-2, 1), (1, -2)],
    (3, 0): [(0, 0), (1, 0), (-2, 0), (1, 2), (-2, -1)],
    (0, 3): [(0, 0), (-1, 0), (2, 0), (-1, -2), (2, 1)],
}

PUNTOS_LINEAS = {1: 100, 2: 300, 3: 500, 4: 800}
PUNTOS_TSPIN = {0: 400, 1: 800, 2: 1200, 3: 1600}
NOMBRES_LINEAS = {1: "SIMPLE", 2: "DOBLE", 3: "TRIPLE", 4: "¡TETRIS!"}


def recortar(forma):
    """Elimina filas y columnas vacías (para dibujar en paneles)."""
    filas = [f for f in forma if any(f)]
    if not filas:
        return [[]]
    cols = [c for c in range(len(filas[0])) if any(f[c] for f in filas)]
    return [[f[c] for c in cols] for f in filas]


# ---------------------------------------------------------------------------
# Récords
# ---------------------------------------------------------------------------
def cargar_scores():
    if not os.path.exists(ARCHIVO_SCORES):
        return []
    try:
        with open(ARCHIVO_SCORES, "r", encoding="utf-8") as f:
            datos = json.load(f)
            if isinstance(datos, list):
                return sorted(datos, key=lambda x: x.get("puntos", 0), reverse=True)[:5]
    except (json.JSONDecodeError, OSError):
        pass
    return []


def guardar_scores(scores):
    scores_ordenados = sorted(scores, key=lambda x: x.get("puntos", 0), reverse=True)[:5]
    try:
        with open(ARCHIVO_SCORES, "w", encoding="utf-8") as f:
            json.dump(scores_ordenados, f, indent=2, ensure_ascii=False)
    except OSError:
        pass
    return scores_ordenados


def es_nuevo_record(puntos, scores):
    if puntos <= 0:
        return False
    if len(scores) < 5:
        return True
    return puntos > scores[-1].get("puntos", 0)


# ---------------------------------------------------------------------------
# Lógica del juego
# ---------------------------------------------------------------------------
class Tetris:
    def __init__(self, nivel_inicial=1):
        self.tablero = [[0] * ANCHO for _ in range(ALTO)]
        self.nivel_inicial = nivel_inicial
        self.nivel = nivel_inicial
        self.puntuacion = 0
        self.lineas = 0
        self.piezas_colocadas = 0
        self.game_over = False
        self.inicio = time.time()
        self.tiempo_pausado = 0.0

        self.bolsa = []
        self.cola = [self._sacar_de_bolsa() for _ in range(3)]
        self.guardada = None
        self.puede_guardar = True

        self.combo = -1
        self.b2b = False
        self.mensajes = []          # [(texto, instante_fin)]
        self.animacion = None       # (filas, instante_fin)

        self.acumulador_gravedad = 0.0
        self.nueva_pieza()

    # -- generación ---------------------------------------------------------
    def _sacar_de_bolsa(self):
        if not self.bolsa:
            self.bolsa = list(FORMAS.keys())
            random.shuffle(self.bolsa)
        return self.bolsa.pop()

    def nueva_pieza(self, nombre=None):
        if nombre is None:
            nombre = self.cola.pop(0)
            self.cola.append(self._sacar_de_bolsa())
        self.pieza = nombre
        self.rotacion = 0
        self.forma = ROTACIONES[nombre][0]
        self.x = (ANCHO - len(self.forma[0])) // 2
        self.y = -1 if nombre == "I" else 0
        self.ultimo_fue_rotacion = False
        self.ultimo_kick = 0
        self.lock_inicio = None
        self.lock_resets = 0
        self.acumulador_gravedad = 0.0
        if self.colisiona(self.x, self.y, self.forma):
            self.game_over = True

    # -- utilidades ---------------------------------------------------------
    def colisiona(self, nx, ny, forma):
        for r, fila in enumerate(forma):
            for c, val in enumerate(fila):
                if val:
                    tx, ty = nx + c, ny + r
                    if tx < 0 or tx >= ANCHO or ty >= ALTO:
                        return True
                    if ty >= 0 and self.tablero[ty][tx]:
                        return True
        return False

    def en_suelo(self):
        return self.colisiona(self.x, self.y + 1, self.forma)

    def y_fantasma(self):
        y = self.y
        while not self.colisiona(self.x, y + 1, self.forma):
            y += 1
        return y

    def velocidad(self):
        """Segundos por fila según la curva de la guía oficial."""
        n = min(self.nivel, 20) - 1
        return max(0.02, (0.8 - n * 0.007) ** n)

    def tiempo_jugado(self):
        return time.time() - self.inicio - self.tiempo_pausado

    def _reset_lock(self):
        if self.lock_inicio is not None and self.lock_resets < MAX_RESETS_LOCK:
            self.lock_inicio = time.time()
            self.lock_resets += 1

    def mensaje(self, texto):
        self.mensajes.append((texto, time.time() + DURACION_MENSAJE))
        self.mensajes = self.mensajes[-3:]

    # -- acciones del jugador -----------------------------------------------
    def mover(self, dx):
        if self.animacion or self.game_over:
            return False
        if not self.colisiona(self.x + dx, self.y, self.forma):
            self.x += dx
            self.ultimo_fue_rotacion = False
            self._reset_lock()
            return True
        return False

    def bajar(self, suave=False):
        if self.animacion or self.game_over:
            return False
        if not self.colisiona(self.x, self.y + 1, self.forma):
            self.y += 1
            self.ultimo_fue_rotacion = False
            if suave:
                self.puntuacion += 1
            return True
        return False

    def rotar(self, sentido=1):
        if self.animacion or self.game_over or self.pieza == "O":
            return False
        origen = self.rotacion
        destino = (origen + sentido) % 4
        nueva_forma = ROTACIONES[self.pieza][destino]
        tabla = _KICKS_I if self.pieza == "I" else _KICKS_JLSTZ
        for i, (dx, dy) in enumerate(tabla[(origen, destino)]):
            if not self.colisiona(self.x + dx, self.y + dy, nueva_forma):
                self.x += dx
                self.y += dy
                self.rotacion = destino
                self.forma = nueva_forma
                self.ultimo_fue_rotacion = True
                self.ultimo_kick = i
                self._reset_lock()
                return True
        return False

    def caida_rapida(self):
        if self.animacion or self.game_over:
            return
        filas = 0
        while not self.colisiona(self.x, self.y + 1, self.forma):
            self.y += 1
            filas += 1
        if filas:
            self.ultimo_fue_rotacion = False
        self.puntuacion += filas * 2
        self.fijar_pieza()

    def guardar(self):
        if self.animacion or self.game_over or not self.puede_guardar:
            return
        actual = self.pieza
        if self.guardada is None:
            self.guardada = actual
            self.nueva_pieza()
        else:
            self.guardada, siguiente = actual, self.guardada
            self.nueva_pieza(siguiente)
        self.puede_guardar = False

    # -- fijado y líneas ----------------------------------------------------
    def _es_tspin(self):
        if self.pieza != "T" or not self.ultimo_fue_rotacion:
            return False
        esquinas = 0
        for dx, dy in ((0, 0), (2, 0), (0, 2), (2, 2)):
            tx, ty = self.x + dx, self.y + dy
            if tx < 0 or tx >= ANCHO or ty >= ALTO or (ty >= 0 and self.tablero[ty][tx]):
                esquinas += 1
        return esquinas >= 3

    def fijar_pieza(self):
        tspin = self._es_tspin()
        fuera_de_tablero = True
        for r, fila in enumerate(self.forma):
            for c, val in enumerate(fila):
                if val:
                    ty = self.y + r
                    if ty >= 0:
                        self.tablero[ty][self.x + c] = val
                        fuera_de_tablero = False
        self.piezas_colocadas += 1
        self.puede_guardar = True

        # "Lock out": la pieza quedó totalmente por encima del tablero
        if fuera_de_tablero:
            self.game_over = True
            return

        completas = [y for y, fila in enumerate(self.tablero) if all(fila)]
        self._puntuar(len(completas), tspin)

        if completas:
            self.animacion = (completas, time.time() + DURACION_ANIM_LINEAS)
        else:
            self.nueva_pieza()

    def _puntuar(self, n, tspin):
        nivel = self.nivel
        if tspin:
            base = PUNTOS_TSPIN[n]
            texto = "T-SPIN" + (f" {NOMBRES_LINEAS[n].strip('¡!')}" if n else "")
        else:
            base = PUNTOS_LINEAS.get(n, 0)
            texto = NOMBRES_LINEAS.get(n, "")

        dificil = n == 4 or (tspin and n > 0)
        if n > 0:
            if dificil and self.b2b:
                base = int(base * 1.5)
                texto = "B2B " + texto
            self.b2b = dificil if dificil else False
            self.combo += 1
            if self.combo > 0:
                self.puntuacion += 50 * self.combo * nivel
                self.mensaje(f"COMBO x{self.combo}")
        else:
            self.combo = -1

        self.puntuacion += base * nivel
        if texto:
            self.mensaje(texto)

        # ¿Tablero vacío? (Perfect clear)
        if n > 0:
            restantes = sum(1 for fila in self.tablero if any(fila)) - n
            if restantes == 0:
                self.puntuacion += 2000 * nivel
                self.mensaje("¡PERFECT CLEAR!")

    def _eliminar_filas(self, filas):
        quitar = set(filas)
        nuevas = [fila for y, fila in enumerate(self.tablero) if y not in quitar]
        self.tablero = [[0] * ANCHO for _ in range(len(quitar))] + nuevas
        self.lineas += len(quitar)
        nivel_previo = self.nivel
        self.nivel = self.nivel_inicial + self.lineas // 10
        if self.nivel > nivel_previo:
            self.mensaje(f"NIVEL {self.nivel}")

    # -- ciclo por frame ----------------------------------------------------
    def actualizar(self, dt):
        if self.game_over:
            return
        ahora = time.time()
        self.mensajes = [(t, fin) for t, fin in self.mensajes if fin > ahora]

        if self.animacion:
            filas, fin = self.animacion
            if ahora >= fin:
                self.animacion = None
                self._eliminar_filas(filas)
                self.nueva_pieza()
            return

        # Gravedad
        self.acumulador_gravedad += dt
        vel = self.velocidad()
        while self.acumulador_gravedad >= vel:
            self.acumulador_gravedad -= vel
            if not self.bajar():
                self.acumulador_gravedad = 0.0
                break

        # Lock delay
        if self.en_suelo():
            if self.lock_inicio is None:
                self.lock_inicio = ahora
            elif ahora - self.lock_inicio >= LOCK_DELAY or self.lock_resets >= MAX_RESETS_LOCK:
                self.fijar_pieza()
        else:
            self.lock_inicio = None


# ---------------------------------------------------------------------------
# Dibujo
# ---------------------------------------------------------------------------
HOLD_X = 2
TABLERO_X = 15
PANEL_X = TABLERO_X + ANCHO * 2 + 8
RANKING_X = PANEL_X + 20
OFFSET_Y = 0
MIN_ANCHO = RANKING_X + 20      # 83 columnas
MIN_ALTO = ALTO + 1             # 21 filas: tablero + borde inferior


def escribir(stdscr, y, x, texto, attr=0):
    """addstr que no revienta si el texto se sale de la pantalla."""
    try:
        stdscr.addstr(y, x, texto, attr)
    except curses.error:
        pass


def inicializar_colores():
    curses.start_color()
    try:
        curses.use_default_colors()
        fondo = -1
    except curses.error:
        fondo = curses.COLOR_BLACK
    naranja = 208 if curses.COLORS >= 256 else curses.COLOR_WHITE
    colores = [
        curses.COLOR_CYAN,     # I
        curses.COLOR_YELLOW,   # O
        curses.COLOR_MAGENTA,  # T
        curses.COLOR_GREEN,    # S
        curses.COLOR_RED,      # Z
        curses.COLOR_BLUE,     # J
        naranja,               # L
    ]
    for idx, color in enumerate(colores, start=1):
        curses.init_pair(idx, color, fondo)
    curses.init_pair(8, curses.COLOR_WHITE, fondo)


def bloque(stdscr, y, x, val, fantasma=False):
    if fantasma:
        escribir(stdscr, y, x, "[]", curses.color_pair(val) | curses.A_DIM)
    else:
        escribir(stdscr, y, x, "[]", curses.color_pair(val) | curses.A_REVERSE | curses.A_BOLD)


def dibujar_mini(stdscr, y, x, nombre, apagada=False):
    forma = recortar(FORMAS[nombre])
    for r, fila in enumerate(forma):
        for c, val in enumerate(fila):
            if val:
                if apagada:
                    escribir(stdscr, y + r, x + c * 2, "[]", curses.A_DIM)
                else:
                    bloque(stdscr, y + r, x + c * 2, val)


def formato_tiempo(seg):
    seg = int(seg)
    return f"{seg // 60:02d}:{seg % 60:02d}"


def dibujar_ranking_y_controles(stdscr, top_scores, oy=OFFSET_Y):
    rx = RANKING_X
    escribir(stdscr, oy + 1, rx, "TOP 5 RÉCORDS", curses.A_BOLD | curses.color_pair(2))
    escribir(stdscr, oy + 2, rx, "-" * 17)
    if not top_scores:
        escribir(stdscr, oy + 3, rx, "Sin récords aún", curses.A_DIM)
    for i, entrada in enumerate(top_scores, start=1):
        nombre = str(entrada.get("nombre", "---"))[:3]
        pts = entrada.get("puntos", 0)
        escribir(stdscr, oy + 2 + i, rx, f"{i}. {nombre:<3} {pts:>9}")

    controles = [
        ("←→ A D", "Mover"),
        ("↓  S", "Bajar"),
        ("↑  X W", "Rotar ↻"),
        ("Z", "Rotar ↺"),
        ("Espacio", "Caída"),
        ("C", "Guardar"),
        ("P  Esc", "Pausa"),
        ("Q", "Salir"),
    ]
    escribir(stdscr, oy + 9, rx, "CONTROLES", curses.A_BOLD)
    for i, (tecla, accion) in enumerate(controles):
        escribir(stdscr, oy + 10 + i, rx, f"{tecla:<8}", curses.color_pair(1))
        escribir(stdscr, oy + 10 + i, rx + 8, accion)


def dibujar(stdscr, juego, top_scores, pausado=False):
    stdscr.erase()
    max_y, max_x = stdscr.getmaxyx()
    if max_y < MIN_ALTO or max_x < MIN_ANCHO:
        escribir(stdscr, 0, 0, f"Aumenta la terminal (mínimo {MIN_ANCHO}x{MIN_ALTO}).")
        escribir(stdscr, 1, 0, f"Actual: {max_x}x{max_y}")
        stdscr.refresh()
        return

    oy, tx = OFFSET_Y, TABLERO_X

    # Bordes (sin fila superior para caber en 21 filas)
    for y in range(ALTO):
        escribir(stdscr, oy + y, tx, "<!")
        escribir(stdscr, oy + y, tx + 2 + ANCHO * 2, "!>")
    escribir(stdscr, oy + ALTO, tx, "<!" + "=" * (ANCHO * 2) + "!>")
    if max_y > oy + ALTO + 1:          # adorno solo si sobra espacio
        escribir(stdscr, oy + ALTO + 1, tx + 2, "\\/" * ANCHO)

    def celda(y, x):
        return oy + y, tx + 2 + x * 2

    filas_anim = set()
    parpadeo = False
    if juego.animacion:
        filas_anim = set(juego.animacion[0])
        parpadeo = int(time.time() * 20) % 2 == 0

    if pausado:
        for y in range(ALTO):
            for x in range(ANCHO):
                escribir(stdscr, *celda(y, x), " .", curses.A_DIM)
        escribir(stdscr, oy + ALTO // 2, tx + ANCHO - 2, " PAUSA ", curses.A_REVERSE | curses.A_BOLD)
        escribir(stdscr, oy + ALTO // 2 + 2, tx + 3, "P para continuar", curses.A_DIM)
    else:
        # Tablero fijo
        for y in range(ALTO):
            for x in range(ANCHO):
                val = juego.tablero[y][x]
                if y in filas_anim:
                    attr = curses.color_pair(8) | curses.A_REVERSE | curses.A_BOLD
                    escribir(stdscr, *celda(y, x), "[]" if parpadeo else "  ", attr)
                elif val:
                    bloque(stdscr, *celda(y, x), val)
                else:
                    escribir(stdscr, *celda(y, x), " .", curses.A_DIM)

        # Fantasma y pieza activa
        if not juego.animacion and not juego.game_over:
            yf = juego.y_fantasma()
            for r, fila in enumerate(juego.forma):
                for c, val in enumerate(fila):
                    if val and yf + r >= 0 and yf != juego.y:
                        bloque(stdscr, *celda(yf + r, juego.x + c), val, fantasma=True)
            for r, fila in enumerate(juego.forma):
                for c, val in enumerate(fila):
                    if val and juego.y + r >= 0:
                        bloque(stdscr, *celda(juego.y + r, juego.x + c), val)

    # Panel izquierdo: pieza guardada
    escribir(stdscr, oy + 1, HOLD_X, "GUARDADA", curses.A_BOLD)
    if juego.guardada:
        dibujar_mini(stdscr, oy + 3, HOLD_X + 1, juego.guardada, apagada=not juego.puede_guardar)
    else:
        escribir(stdscr, oy + 3, HOLD_X + 1, "(C)", curses.A_DIM)

    # Mensajes (combos, tetris, etc.)
    for i, (texto, _) in enumerate(juego.mensajes):
        escribir(stdscr, oy + 8 + i * 2, HOLD_X - 1, texto[:12].center(12),
                 curses.A_BOLD | curses.color_pair(2))

    # Panel central: siguientes y estadísticas
    px = PANEL_X
    escribir(stdscr, oy + 1, px, "SIGUIENTES", curses.A_BOLD)
    for i, nombre in enumerate(juego.cola):
        dibujar_mini(stdscr, oy + 3 + i * 3, px + 1, nombre)

    stats = [
        ("Puntos", f"{juego.puntuacion}"),
        ("Nivel", f"{juego.nivel}"),
        ("Líneas", f"{juego.lineas}"),
        ("Piezas", f"{juego.piezas_colocadas}"),
        ("Tiempo", formato_tiempo(juego.tiempo_jugado())),
    ]
    for i, (k, v) in enumerate(stats):
        escribir(stdscr, oy + 13 + i, px, f"{k:<7}")
        escribir(stdscr, oy + 13 + i, px + 7, f"{v:>9}", curses.A_BOLD)

    # Barra de progreso hacia el siguiente nivel
    progreso = juego.lineas % 10
    escribir(stdscr, oy + 19, px, "Sig. nivel")
    escribir(stdscr, oy + 20, px, "#" * progreso, curses.color_pair(4) | curses.A_BOLD)
    escribir(stdscr, oy + 20, px + progreso, "-" * (10 - progreso), curses.A_DIM)

    dibujar_ranking_y_controles(stdscr, top_scores)
    stdscr.refresh()


# ---------------------------------------------------------------------------
# Pantallas
# ---------------------------------------------------------------------------
LOGO = [
    "TTTTT EEEE TTTTT RRRR  III  SSSS",
    "  T   E      T   R   R  I  S    ",
    "  T   EEE    T   RRRR   I   SSS ",
    "  T   E      T   R  R   I      S",
    "  T   EEEE   T   R   R III SSSS ",
]


def pantalla_inicio(stdscr, top_scores):
    """Devuelve el nivel inicial elegido o None si el jugador sale."""
    stdscr.nodelay(False)
    nivel = 1
    while True:
        stdscr.erase()
        max_y, max_x = stdscr.getmaxyx()
        if max_y < MIN_ALTO or max_x < MIN_ANCHO:
            escribir(stdscr, 0, 0, f"Aumenta la terminal (mínimo {MIN_ANCHO}x{MIN_ALTO}).")
        else:
            for i, linea in enumerate(LOGO):
                for j, ch in enumerate(linea):
                    if ch != " ":
                        color = "TETRIS".find(ch) + 1 if ch in "TERIS" else 1
                        escribir(stdscr, 2 + i, 4 + j, ch, curses.color_pair(color) | curses.A_BOLD)
            escribir(stdscr, 8, 4, "C  L  I", curses.A_DIM)
            escribir(stdscr, 11, 4, "Nivel inicial:  ")
            escribir(stdscr, 11, 20, f"◀ {nivel:>2} ▶", curses.A_BOLD | curses.color_pair(2))
            escribir(stdscr, 13, 4, "←/→  cambiar nivel")
            escribir(stdscr, 14, 4, "Enter / Espacio  jugar")
            escribir(stdscr, 15, 4, "Q  salir")
            dibujar_ranking_y_controles(stdscr, top_scores)
        stdscr.refresh()

        tecla = stdscr.getch()
        if tecla in (ord('q'), ord('Q')):
            return None
        if tecla in (curses.KEY_LEFT, ord('a'), ord('A')):
            nivel = max(1, nivel - 1)
        elif tecla in (curses.KEY_RIGHT, ord('d'), ord('D')):
            nivel = min(15, nivel + 1)
        elif tecla in (10, 13, curses.KEY_ENTER, ord(' ')):
            return nivel


def pedir_iniciales(stdscr, puntos):
    stdscr.nodelay(False)
    y, x = OFFSET_Y + 8, TABLERO_X + 1
    nombre = ""
    curses.flushinp()
    while True:
        escribir(stdscr, y, x, "   ¡NUEVO RÉCORD!     ", curses.A_REVERSE | curses.A_BOLD | curses.color_pair(2))
        escribir(stdscr, y + 1, x, f"  Puntos: {puntos:<12}", curses.A_REVERSE)
        escribir(stdscr, y + 2, x, f"  Iniciales: {nombre:_<3}       ", curses.A_REVERSE)
        escribir(stdscr, y + 3, x, "  Enter: guardar      ", curses.A_REVERSE | curses.A_DIM)
        escribir(stdscr, y + 4, x, "  Esc: no guardar     ", curses.A_REVERSE | curses.A_DIM)
        stdscr.refresh()
        tecla = stdscr.getch()
        if tecla in (10, 13, curses.KEY_ENTER) and nombre:
            return nombre
        if tecla == 27:
            return None
        if tecla in (curses.KEY_BACKSPACE, 127, 8):
            nombre = nombre[:-1]
        elif 0 <= tecla < 256 and chr(tecla).isalnum() and len(nombre) < 3:
            nombre += chr(tecla).upper()


def pantalla_game_over(stdscr, juego):
    """Devuelve True si el jugador quiere jugar otra vez."""
    stdscr.nodelay(False)
    y, x = OFFSET_Y + 8, TABLERO_X + 3
    escribir(stdscr, y, x, "    GAME OVER     ", curses.A_REVERSE | curses.A_BOLD | curses.color_pair(5))
    escribir(stdscr, y + 1, x, f" Puntos: {juego.puntuacion:<9}", curses.A_REVERSE)
    escribir(stdscr, y + 2, x, f" Tiempo: {formato_tiempo(juego.tiempo_jugado()):<9}", curses.A_REVERSE)
    escribir(stdscr, y + 4, x, " R: otra vez      ", curses.A_REVERSE)
    escribir(stdscr, y + 5, x, " Q: salir         ", curses.A_REVERSE)
    stdscr.refresh()
    time.sleep(0.4)
    curses.flushinp()
    while True:
        tecla = stdscr.getch()
        if tecla in (ord('r'), ord('R'), 10, 13, curses.KEY_ENTER):
            return True
        if tecla in (ord('q'), ord('Q'), 27):
            return False


# ---------------------------------------------------------------------------
# Bucle principal
# ---------------------------------------------------------------------------
def partida(stdscr, top_scores, nivel_inicial):
    """Juega una partida. Devuelve el objeto Tetris al terminar."""
    stdscr.nodelay(True)
    juego = Tetris(nivel_inicial)
    pausado = False
    pausa_desde = None
    ultimo = time.time()
    salir = False

    while not juego.game_over and not salir:
        # Procesar todas las teclas pendientes en este frame
        while True:
            tecla = stdscr.getch()
            if tecla == -1:
                break
            if tecla in (ord('q'), ord('Q')):
                salir = True
                break
            if tecla in (ord('p'), ord('P'), 27):
                pausado = not pausado
                if pausado:
                    pausa_desde = time.time()
                else:
                    juego.tiempo_pausado += time.time() - pausa_desde
                continue
            if pausado:
                continue
            if tecla in (curses.KEY_LEFT, ord('a'), ord('A')):
                juego.mover(-1)
            elif tecla in (curses.KEY_RIGHT, ord('d'), ord('D')):
                juego.mover(1)
            elif tecla in (curses.KEY_DOWN, ord('s'), ord('S')):
                if juego.bajar(suave=True):
                    juego.acumulador_gravedad = 0.0
            elif tecla in (curses.KEY_UP, ord('x'), ord('X'), ord('w'), ord('W')):
                juego.rotar(1)
            elif tecla in (ord('z'), ord('Z')):
                juego.rotar(-1)
            elif tecla == ord(' '):
                juego.caida_rapida()
            elif tecla in (ord('c'), ord('C')):
                juego.guardar()

        ahora = time.time()
        dt = ahora - ultimo
        ultimo = ahora
        if not pausado:
            juego.actualizar(dt)

        dibujar(stdscr, juego, top_scores, pausado)
        time.sleep(1 / FPS)

    if salir and pausado and pausa_desde:
        juego.tiempo_pausado += time.time() - pausa_desde
    return juego, salir


def main(stdscr):
    curses.curs_set(0)
    stdscr.keypad(True)
    inicializar_colores()
    top_scores = cargar_scores()

    nivel = pantalla_inicio(stdscr, top_scores)
    while nivel is not None:
        juego, salio = partida(stdscr, top_scores, nivel)
        dibujar(stdscr, juego, top_scores)

        if es_nuevo_record(juego.puntuacion, top_scores):
            nombre = pedir_iniciales(stdscr, juego.puntuacion)
            if nombre is not None:
                top_scores.append({
                    "nombre": nombre,
                    "puntos": juego.puntuacion,
                    "nivel": juego.nivel,
                    "lineas": juego.lineas,
                    "tiempo": int(juego.tiempo_jugado()),
                })
                top_scores = guardar_scores(top_scores)
            dibujar(stdscr, juego, top_scores)

        if salio and juego.puntuacion == 0:
            break
        if not pantalla_game_over(stdscr, juego):
            break


if __name__ == "__main__":
    os.environ.setdefault("ESCDELAY", "25")
    try:
        curses.wrapper(main)
    except KeyboardInterrupt:
        pass
