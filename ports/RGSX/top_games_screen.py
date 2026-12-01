"""The Top Games screens of the device app: consoles, ranked list, download options."""
import logging
import threading
import time

import pygame

import config
import controls
import display
import top_games
from language import _
from top_games_names import base_name
from utils import fit_font, format_game_size, get_clean_display_name, truncate_text_end, truncate_text_middle

logger = logging.getLogger(__name__)

SYSTEMS, GAMES, OPTIONS = "top_systems", "top_games", "top_options"
STATES = (SYSTEMS, GAMES, OPTIONS)
STATE_CHECK_SECONDS = 3
# Below this height every list row counts: smaller title, no credit line.
SMALL_SCREEN_HEIGHT = 480
OWNED_COLORS = {"owned": (100, 255, 100), "downloaded": (255, 220, 100)}
NOT_FOUND_COLOR = (175, 175, 175)


def _repeat_value(event):
    if event.type == pygame.KEYDOWN:
        return event.key
    if event.type == pygame.JOYBUTTONDOWN:
        return event.button
    if event.type == pygame.JOYAXISMOTION:
        return event.axis, event.value
    return event.value


class ListView:
    def __init__(self):
        self.items = []
        self.selected = 0
        self.scroll = 0

    def reset(self, items=()):
        self.items = list(items)
        self.selected = 0
        self.scroll = 0

    def current(self):
        return self.items[self.selected] if self.items else None

    def clamp(self):
        self.selected = max(0, min(self.selected, len(self.items) - 1))

    def move(self, event, page_size):
        if controls.is_input_matched(event, "up"):
            if self.selected > 0:
                self.selected -= 1
                controls.update_key_state("up", True, event.type, _repeat_value(event))
        elif controls.is_input_matched(event, "down"):
            if self.selected < len(self.items) - 1:
                self.selected += 1
                controls.update_key_state("down", True, event.type, _repeat_value(event))
        elif controls.is_input_matched(event, "page_up") or controls.is_input_matched(event, "left"):
            self.selected = max(0, self.selected - page_size)
        elif controls.is_input_matched(event, "page_down") or controls.is_input_matched(event, "right"):
            self.selected = min(max(0, len(self.items) - 1), self.selected + page_size)


class TopGamesScreen:
    def __init__(self):
        self.systems = ListView()
        self.games = ListView()
        self.options = ListView()
        self.return_state = "platform"
        self.folder = ""
        self.system_name = ""
        self.options_title = ""
        self.options_note = ""
        self.places = {}
        self.page_size = 10
        self.list_loading = False
        self.searching = False
        self.search_filters = None
        self.seen_platforms = []
        # Each load or search has a number, so a late answer can be recognised and dropped.
        self.list_request = 0
        self.search_request = 0
        self.list_answer = None
        self.search_answer = None
        self.list_failed = False
        self.warned_sources = set()
        self.latest_state = None
        self.loaded_state = None
        self.state_reading = False
        self.state_read_at = 0
        self.list_request_done = 0

    def open(self, return_state):
        self.return_state = return_state
        self._refresh_systems()
        groups = getattr(config, "platform_groups", [])
        highlighted = ""
        if return_state == "game" and 0 <= config.current_platform < len(config.platforms):
            highlighted = config.platforms[config.current_platform]
        elif 0 <= config.selected_platform < len(groups) and groups[config.selected_platform].get("platforms"):
            highlighted = groups[config.selected_platform]["platforms"][0]
        folders = [system["folder"] for system in self.systems.items]
        folder = top_games.folder_of(highlighted) if highlighted else ""
        if folder in folders:
            self.systems.selected = folders.index(folder)
        config.menu_state = SYSTEMS
        config.needs_redraw = True

    def _refresh_systems(self):
        self.seen_platforms = list(config.platforms)
        self.systems.items = top_games.list_systems(set(config.platforms))
        self.systems.clamp()

    # Background work. Workers only publish results; the main loop decides what to do with them.

    def _load_list(self, show_loading=True):
        self.list_request += 1
        self.loaded_state = None
        self.list_loading = show_loading
        threading.Thread(target=self._fetch_list, args=(self.list_request, self.folder), daemon=True).start()

    def _fetch_list(self, request, folder):
        state = games = None
        try:
            # Read before the list: whatever changes during the load will still differ and reload it.
            state = top_games.list_state(folder)
            games = top_games.get_list(folder, set(config.platforms)) or []
        except Exception as exc:
            logger.error(f"Top games list failed for {folder}: {exc}")
        if request == self.list_request:
            self.list_answer = (request, state, games)

    def _search(self, title):
        self.searching = True
        threading.Thread(target=self._fetch_search, args=(self.search_request, self.folder, title), daemon=True).start()

    def _fetch_search(self, request, folder, title):
        try:
            options = top_games.search_console(folder, title, set(config.platforms))
        except Exception as exc:
            logger.error(f"Top games search failed for {title}: {exc}")
            options = []
        if request == self.search_request:
            self.search_answer = (request, options)

    def _apply_answers(self):
        list_answer = self.list_answer
        if list_answer and list_answer[0] == self.list_request:
            self.list_request_done = list_answer[0]
            self.list_answer = None
            _, self.loaded_state, games = list_answer
            # A failed reload keeps what is on screen; the next check tries again.
            self.list_failed = games is None
            if games is not None:
                self.games.items = games
                self.games.clamp()
                self._refresh_open_options()
            self.list_loading = False
            config.needs_redraw = True
        search_answer = self.search_answer
        if search_answer and search_answer[0] == self.search_request and self.searching:
            self.search_answer = None
            self.options.reset(search_answer[1])
            self.options_note = "web_top_closest" if search_answer[1] else "web_top_nothing_close"
            self.searching = False
            config.needs_redraw = True

    def _refresh_open_options(self):
        # Filters or the catalog may have changed what can be offered for the game on screen.
        if config.menu_state != OPTIONS or self.searching:
            return
        game = next((g for g in self.games.items if g["title"] == self.options_title), None)
        if not game:
            return
        if not game["in_catalog"]:
            # Closest names come from a search, not the list. Not on every reload: it blocks the buttons meanwhile.
            filters = self.loaded_state["filters"]
            if filters != self.search_filters:
                self.search_filters = filters
                self.search_request += 1
                self._search(game["title"])
            return
        names = [option["name"] for option in game["options"]]
        current = self.options.current()
        self.options.items = game["options"]
        self.options.selected = names.index(current["name"]) if current and current["name"] in names else 0
        self.options.clamp()
        self.options_note = "" if names else "web_top_unavailable"

    def _read_state(self, folder):
        try:
            self.latest_state = top_games.list_state(folder)
        except Exception as exc:
            logger.debug(f"Top games state unreadable: {exc}")
        self.state_reading = False

    # Called every frame

    def update(self):
        if config.menu_state not in STATES:
            # Back from the pause menu, a catalog update must be seen before anything is confirmed.
            self.state_read_at = 0
            return
        self._apply_answers()
        if config.platforms != self.seen_platforms:
            # Sources hidden from the pause menu: the screen may show what is no longer allowed.
            self._refresh_systems()
            if config.menu_state != SYSTEMS:
                config.menu_state = GAMES
                self._load_list()
            config.needs_redraw = True
        elif config.menu_state != SYSTEMS:
            self._follow_changes()

    def _follow_changes(self):
        # On a thread: the database can stay busy for seconds during a sync or a web download.
        if not self.state_reading and time.time() - self.state_read_at >= STATE_CHECK_SECONDS:
            self.state_read_at = time.time()
            self.state_reading = True
            threading.Thread(target=self._read_state, args=(self.folder,), daemon=True).start()
        # Taken once: an answer older than the list must not reload it again on every frame.
        latest, self.latest_state = self.latest_state, None
        loaded = self.loaded_state
        if latest and self.list_request_done == self.list_request and latest["folder"] == self.folder and latest != loaded:
            catalog_changed = bool(loaded) and latest["catalog"] != loaded["catalog"]
            if catalog_changed:
                config.menu_state = GAMES
            # After a catalog change what is on screen may hold old download addresses: not selectable.
            self._load_list(show_loading=catalog_changed)

    # Input

    def handle_input(self, event):
        config.needs_redraw = True
        {SYSTEMS: self._systems_input, GAMES: self._games_input, OPTIONS: self._options_input}[config.menu_state](event)

    def _systems_input(self, event):
        self.systems.move(event, self.page_size)
        if controls.is_input_matched(event, "confirm") and self.systems.items:
            system = self.systems.current()
            self.folder = system["folder"]
            self.system_name = system["name"]
            self.games.reset()
            self.games.selected, self.games.scroll = self.places.get(self.folder, (0, 0))
            self._load_list()
            config.menu_state = GAMES
        elif controls.is_input_matched(event, "cancel"):
            self.list_request += 1
            config.menu_state = controls.validate_menu_state(self.return_state)

    def _games_input(self, event):
        if not self.list_loading:
            self.games.move(event, self.page_size)
            self.places[self.folder] = (self.games.selected, self.games.scroll)
        if controls.is_input_matched(event, "confirm") and self.games.items and not self.list_loading:
            self._open_game(self.games.current())
        elif controls.is_input_matched(event, "cancel"):
            self.list_request += 1
            self.list_loading = False
            config.menu_state = SYSTEMS

    def _options_input(self, event):
        self.options.move(event, self.page_size)
        option = self.options.current() if not self.searching else None
        if controls.is_input_matched(event, "confirm") and option:
            self._download(option, False)
        elif controls.is_input_matched(event, "clear_history") and option:
            self._download(option, True)
        elif controls.is_input_matched(event, "cancel"):
            self.search_request += 1
            self.searching = False
            config.menu_state = GAMES

    def _open_game(self, game):
        self.options.reset(game["options"])
        self.options_title = game["title"]
        self.options_note = ""
        self.search_request += 1
        self.searching = False
        config.menu_state = OPTIONS
        if not game["options"]:
            if game["in_catalog"]:
                self.options_note = "web_top_unavailable"
            else:
                self.search_filters = (self.loaded_state or {}).get("filters")
                self._search(game["title"])

    def _download(self, option, queue_only):
        label = controls._get_platform_label(option["platform"])
        # Once per source, as normal lists do: the warning would cover a confirmation asked below.
        if controls._is_1fichier_platform(option["platform"], label) and label not in self.warned_sources:
            self.warned_sources.add(label)
            controls._warn_missing_api_key_for_1fichier_platform(label)
        controls._download_search_result({
            "url": option["url"],
            "platform_id": option["platform"],
            "game_name": option["name"],
            "display_name": get_clean_display_name(option["name"], option["platform"]),
        }, queue_only)

    # Drawing

    def draw(self, surface):
        surface.blit(display.OVERLAY, (0, 0))
        credit = _("web_top_credit").format(top_games.built_date()) if config.screen_height >= SMALL_SCREEN_HEIGHT else ""
        if config.menu_state == SYSTEMS:
            self._draw_systems(surface, credit)
        elif config.menu_state == GAMES:
            self._draw_games(surface, credit)
        else:
            self._draw_options(surface)

    def _draw_systems(self, surface, credit):
        if not self.systems.items:
            _draw_message(surface, _("web_top_no_lists"))
            return
        rows = [("", system["name"], [], None) for system in self.systems.items]
        self._draw_panel(surface, _("web_tab_top"), credit, rows, self.systems, [])

    def _draw_games(self, surface, credit):
        if self.list_loading:
            _draw_message(surface, _("web_loading_games"))
            return
        if not self.games.items:
            _draw_message(surface, _("web_error") if self.list_failed else _("web_top_no_lists"))
            return
        show_score = config.screen_width >= 900
        widths = [max(110, config.small_font.size(_("web_top_not_found"))[0] + 12)] + ([90] if show_score else [])
        rows = []
        for game in self.games.items:
            # Green as in the game list; yellow when the file has left the folder.
            color = OWNED_COLORS.get(game["owned"]) or (None if game["in_catalog"] else NOT_FOUND_COLOR)
            prefix = "[>] " if game["owned"] else ""
            cells = [game["year"] if game["in_catalog"] else _("web_top_not_found")]
            if show_score:
                cells.append(f'{game["score"]:.2f}')
            rows.append((str(game["rank"]), prefix + game["title"], cells, color))
        self._draw_panel(surface, self.system_name, credit, rows, self.games, widths)

    def _draw_options(self, surface):
        if self.searching:
            _draw_message(surface, _("web_loading_games"))
            return
        note = _(self.options_note) if self.options_note else ""
        if not self.options.items:
            _draw_message(surface, note)
            return
        rows = [("", base_name(option["name"]), [option["source"], format_game_size(option["size"]) or "N/A"], None)
                for option in self.options.items]
        self._draw_panel(surface, self.options_title, note, rows, self.options, [110, 130])

    def _draw_panel(self, surface, title, note, rows, view, right_widths):
        """Titled list. Each row is (left text, name, right cells, name color)."""
        title_bottom = _draw_title(surface, title)
        line_height = config.small_font.get_height() + 10
        panel_top = title_bottom + 12
        note_rows = 1 if note else 0
        bottom_margin = display.get_search_list_bottom_margin(False)
        self.page_size = max(1, (config.screen_height - panel_top - bottom_margin - 20) // line_height - note_rows)
        panel = pygame.Rect(int(0.025 * config.screen_width), panel_top, int(0.95 * config.screen_width),
                            (self.page_size + note_rows) * line_height + 20)
        pygame.draw.rect(surface, display.THEME_COLORS["button_idle"], panel, border_radius=12)
        pygame.draw.rect(surface, display.THEME_COLORS["border"], panel, 2, border_radius=12)
        if note:
            note_font, note_text = fit_font(note, 22, panel.width - 40)
            note_surface = note_font.render(note_text, True, display.THEME_COLORS["text"])
            surface.blit(note_surface, note_surface.get_rect(midleft=(panel.left + 20, panel.top + 10 + line_height // 2)))

        view.scroll = max(0, min(view.scroll, max(0, len(rows) - self.page_size)))
        if view.selected < view.scroll:
            view.scroll = view.selected
        elif view.selected >= view.scroll + self.page_size:
            view.scroll = view.selected - self.page_size + 1

        list_top = panel.top + 10 + note_rows * line_height
        left_width = config.small_font.size("100")[0] + 16 if rows[0][0] else 0
        name_x = panel.left + 20 + left_width
        name_width = max(40, panel.right - 24 - sum(right_widths) - name_x)
        for i in range(view.scroll, min(view.scroll + self.page_size, len(rows))):
            center_y = list_top + (i - view.scroll) * line_height + line_height // 2
            _draw_row(surface, rows[i], i == view.selected, panel, center_y, line_height, name_x, name_width, right_widths)
        if len(rows) > self.page_size:
            display.draw_game_scrollbar(surface, view.scroll, len(rows), self.page_size, panel.right - 10, panel.top, panel.height)


def _draw_title(surface, title):
    """Returns the bottom edge of the title box."""
    colors = display.THEME_COLORS
    font, title = fit_font(title, 40 if config.screen_height >= SMALL_SCREEN_HEIGHT else 26, config.screen_width - 100)
    text = font.render(title, True, colors["text"])
    box = text.get_rect().inflate(60, 20)
    box.midtop = (config.screen_width // 2, 10)
    pygame.draw.rect(surface, colors["button_idle"], box, border_radius=12)
    pygame.draw.rect(surface, colors["border"], box, 2, border_radius=12)
    surface.blit(text, text.get_rect(center=box.center))
    return box.bottom


def _draw_row(surface, row, is_selected, panel, center_y, line_height, name_x, name_width, right_widths):
    colors = display.THEME_COLORS
    font = config.small_font
    left, name, cells, name_color = row
    if is_selected:
        highlight = pygame.Surface((panel.width - 40, line_height - 2), pygame.SRCALPHA)
        highlight.fill((*colors["fond_lignes"][:3], 70))
        surface.blit(highlight, (panel.left + 20, center_y - highlight.get_height() // 2))
    if left:
        text = font.render(left, True, colors["text"])
        surface.blit(text, text.get_rect(midright=(name_x - 12, center_y)))
    color = name_color or (colors["fond_lignes"] if is_selected else colors["text"])
    text = font.render(truncate_text_middle(name, font, name_width, is_filename=False), True, color)
    surface.blit(text, text.get_rect(midleft=(name_x, center_y)))
    right = panel.right - 24
    for cell, width in zip(reversed(cells), reversed(right_widths)):
        text = font.render(truncate_text_end(cell, font, width - 8), True, colors["text"])
        surface.blit(text, text.get_rect(midright=(right, center_y)))
        right -= width


def _draw_message(surface, message):
    font, lines = display.fit_wrapped_text(message, 32, config.screen_width - 100, config.screen_height // 2)
    line_height = font.get_height() + 5
    top = (config.screen_height - len(lines) * line_height) // 2
    for i, line in enumerate(lines):
        text = font.render(line, True, display.THEME_COLORS["text"])
        surface.blit(text, text.get_rect(center=(config.screen_width // 2, top + i * line_height + line_height // 2)))


top_screen = TopGamesScreen()
