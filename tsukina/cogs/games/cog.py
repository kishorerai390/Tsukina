"""Games & interactive challenges cog."""

from __future__ import annotations

import asyncio
import random
import time

import discord
from discord.ext import commands

from tsukina.core.cooldowns import scoped_cooldown
from tsukina.ui.embeds import (
    CYBER_VOID_ACCENT,
    CYBER_VOID_PRIMARY,
    CYBER_VOID_SUCCESS,
    CYBER_VOID_WARNING,
    cyber_embed,
    error_embed,
    success_embed,
)

_SFW_WORDS: tuple[str, ...] = (
    "tsukina", "cyberpunk", "nebula", "sakura", "katana", "starlight", "discord", "python", "phantom", "aurora",
)

_QUIZ_BANK: tuple[tuple[str, tuple[str, ...], int, str], ...] = (
    ("Which planet is known as the Red Planet?", ("Venus", "Mars", "Jupiter", "Saturn"), 1, "Mars appears red due to iron oxide on its surface."),
    ("What is the chemical symbol for gold?", ("Ag", "Fe", "Au", "Cu"), 2, "Au comes from the Latin word 'aurum'."),
    ("Which language is discord.py written in?", ("Python", "Rust", "Go", "Ruby"), 0, "discord.py is an async Python library."),
    ("How many bits are in a byte?", ("4", "8", "16", "32"), 1, "One byte equals 8 bits."),
)

_WYR_PROMPTS: tuple[tuple[str, str], ...] = (
    ("Explore deep space", "Explore the deep ocean"),
    ("Have super speed", "Have telekinesis"),
    ("Live in an anime world", "Live in a cyberpunk city"),
)

_NHIE_PROMPTS: tuple[str, ...] = (
    "Never have I ever stayed up all night watching anime.",
    "Never have I ever forgotten to save my code before closing an editor.",
    "Never have I ever eaten breakfast for dinner.",
    "Never have I ever talked to a pet as if it understood every word.",
)

_FASTTYPE_SENTENCES: tuple[str, ...] = (
    "cyberpunk neon lights shine bright",
    "sakura petals fall in the night",
    "quick silver fox jumps over logs",
)


def rps_outcome(player: str, bot_choice: str) -> str:
    if player == bot_choice:
        return "draw"
    wins = {("rock", "scissors"), ("paper", "rock"), ("scissors", "paper")}
    return "win" if (player, bot_choice) in wins else "loss"


def ttt_winner(board: list[str]) -> str | None:
    lines = (
        (0, 1, 2), (3, 4, 5), (6, 7, 8),
        (0, 3, 6), (1, 4, 7), (2, 5, 8),
        (0, 4, 8), (2, 4, 6),
    )
    for a, b, c in lines:
        if board[a] != "" and board[a] == board[b] == board[c]:
            return board[a]
    return None


def c4_drop(grid: list[list[str]], col: int, token: str) -> int | None:
    if col < 0 or col >= 7:
        return None
    for row in range(5, -1, -1):
        if grid[row][col] == "":
            grid[row][col] = token
            return row
    return None


def c4_winner(grid: list[list[str]]) -> str | None:
    for r in range(6):
        for c in range(7):
            tok = grid[r][c]
            if not tok:
                continue
            if c + 3 < 7 and tok == grid[r][c + 1] == grid[r][c + 2] == grid[r][c + 3]:
                return tok
            if r + 3 < 6 and tok == grid[r + 1][c] == grid[r + 2][c] == grid[r + 3][c]:
                return tok
            if r + 3 < 6 and c + 3 < 7 and tok == grid[r + 1][c + 1] == grid[r + 2][c + 2] == grid[r + 3][c + 3]:
                return tok
            if r + 3 < 6 and c - 3 >= 0 and tok == grid[r + 1][c - 1] == grid[r + 2][c - 2] == grid[r + 3][c - 3]:
                return tok
    return None


class HangmanGame:
    """In-memory Hangman state."""

    def __init__(self, word: str, max_wrong: int = 6) -> None:
        self.word = word.lower()
        self.guessed: set[str] = set()
        self.wrong: int = 0
        self.max_wrong = max_wrong

    def guess(self, letter: str) -> str:
        ch = letter.strip().lower()
        if len(ch) != 1 or not ch.isalpha():
            return "invalid"
        if ch in self.guessed:
            return "duplicate"
        self.guessed.add(ch)
        if ch not in self.word:
            self.wrong += 1
            return "miss"
        return "hit"

    @property
    def masked(self) -> str:
        return " ".join(c if c in self.guessed else "_" for c in self.word)

    @property
    def won(self) -> bool:
        return all(c in self.guessed for c in self.word)

    @property
    def lost(self) -> bool:
        return self.wrong >= self.max_wrong


class _BaseGameView(discord.ui.View):
    def __init__(self, allowed_ids: set[int], *, timeout: float = 90.0) -> None:
        super().__init__(timeout=timeout)
        self.allowed_ids = allowed_ids
        self.lock = asyncio.Lock()
        self.finished = False
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id not in self.allowed_ids:
            await interaction.response.send_message(
                embed=error_embed("Not Your Game", "You are not a participant in this game.", footer="TSUKINA • GAMES"),
                ephemeral=True,
            )
            return False
        return True

    def disable_all(self) -> None:
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = True

    async def on_timeout(self) -> None:
        self.finished = True
        self.disable_all()
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class RPSView(_BaseGameView):
    def __init__(self, player_id: int) -> None:
        super().__init__({player_id}, timeout=60.0)

    async def _play(self, interaction: discord.Interaction, choice: str) -> None:
        async with self.lock:
            if self.finished:
                await interaction.response.send_message("This game has already ended.", ephemeral=True)
                return
            self.finished = True
            self.disable_all()
            bot_choice = random.choice(("rock", "paper", "scissors"))
            outcome = rps_outcome(choice, bot_choice)
            color = CYBER_VOID_SUCCESS if outcome == "win" else (CYBER_VOID_WARNING if outcome == "draw" else CYBER_VOID_PRIMARY)
            embed = cyber_embed(
                "Rock Paper Scissors",
                f"You chose **{choice.title()}** • Tsukina chose **{bot_choice.title()}**\nResult: **{outcome.upper()}**",
                color=color,
                footer="TSUKINA • GAMES",
            )
            await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Rock", style=discord.ButtonStyle.primary, emoji="🪨")
    async def rock_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._play(interaction, "rock")

    @discord.ui.button(label="Paper", style=discord.ButtonStyle.primary, emoji="📄")
    async def paper_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._play(interaction, "paper")

    @discord.ui.button(label="Scissors", style=discord.ButtonStyle.primary, emoji="✂️")
    async def scissors_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await self._play(interaction, "scissors")


class TicTacToeButton(discord.ui.Button["TicTacToeView"]):
    def __init__(self, idx: int) -> None:
        super().__init__(label="\u200b", style=discord.ButtonStyle.secondary, row=idx // 3)
        self.idx = idx

    async def callback(self, interaction: discord.Interaction) -> None:
        assert self.view is not None
        await self.view.handle_move(interaction, self.idx, self)


class TicTacToeView(_BaseGameView):
    def __init__(self, p1_id: int, p2_id: int) -> None:
        super().__init__({p1_id, p2_id}, timeout=120.0)
        self.players = [p1_id, p2_id]
        self.turn = 0
        self.board = [""] * 9
        for i in range(9):
            self.add_item(TicTacToeButton(i))

    async def handle_move(self, interaction: discord.Interaction, idx: int, btn: TicTacToeButton) -> None:
        async with self.lock:
            if self.finished:
                await interaction.response.send_message("Game already ended.", ephemeral=True)
                return
            if interaction.user.id != self.players[self.turn]:
                await interaction.response.send_message("It is not your turn.", ephemeral=True)
                return
            if self.board[idx] != "":
                await interaction.response.send_message("That square is already taken.", ephemeral=True)
                return

            mark = "X" if self.turn == 0 else "O"
            self.board[idx] = mark
            btn.label = mark
            btn.style = discord.ButtonStyle.primary if mark == "X" else discord.ButtonStyle.danger
            btn.disabled = True

            winner = ttt_winner(self.board)
            if winner:
                self.finished = True
                self.disable_all()
                embed = success_embed("Tic-Tac-Toe", f"<@{interaction.user.id}> (`{winner}`) wins!", footer="TSUKINA • GAMES")
            elif all(c != "" for c in self.board):
                self.finished = True
                self.disable_all()
                embed = cyber_embed("Tic-Tac-Toe", "It's a **draw**!", color=CYBER_VOID_WARNING, footer="TSUKINA • GAMES")
            else:
                self.turn = 1 - self.turn
                embed = cyber_embed("Tic-Tac-Toe", f"Turn: <@{self.players[self.turn]}> (`{'X' if self.turn == 0 else 'O'}`)", color=CYBER_VOID_ACCENT, footer="TSUKINA • GAMES")

            await interaction.response.edit_message(embed=embed, view=self)


class Connect4Button(discord.ui.Button["Connect4View"]):
    def __init__(self, col: int) -> None:
        super().__init__(label=str(col + 1), style=discord.ButtonStyle.secondary, row=col // 4)
        self.col = col

    async def callback(self, interaction: discord.Interaction) -> None:
        assert self.view is not None
        await self.view.handle_drop(interaction, self.col)


class Connect4View(_BaseGameView):
    def __init__(self, p1_id: int, p2_id: int) -> None:
        super().__init__({p1_id, p2_id}, timeout=120.0)
        self.players = [p1_id, p2_id]
        self.turn = 0
        self.grid: list[list[str]] = [[""] * 7 for _ in range(6)]
        for c in range(7):
            self.add_item(Connect4Button(c))

    def render_board(self) -> str:
        mapping = {"": "⚫", "R": "🔴", "Y": "🟡"}
        rows = ["".join(mapping[cell] for cell in row) for row in self.grid]
        return "\n".join(rows) + "\n1️⃣2️⃣3️⃣4️⃣5️⃣6️⃣7️⃣"

    async def handle_drop(self, interaction: discord.Interaction, col: int) -> None:
        async with self.lock:
            if self.finished:
                await interaction.response.send_message("Game already ended.", ephemeral=True)
                return
            if interaction.user.id != self.players[self.turn]:
                await interaction.response.send_message("It is not your turn.", ephemeral=True)
                return
            tok = "R" if self.turn == 0 else "Y"
            if c4_drop(self.grid, col, tok) is None:
                await interaction.response.send_message("That column is full!", ephemeral=True)
                return

            winner = c4_winner(self.grid)
            if winner:
                self.finished = True
                self.disable_all()
                embed = success_embed("Connect Four", f"<@{interaction.user.id}> wins!\n\n{self.render_board()}", footer="TSUKINA • GAMES")
            elif all(self.grid[0][c] != "" for c in range(7)):
                self.finished = True
                self.disable_all()
                embed = cyber_embed("Connect Four", f"Draw!\n\n{self.render_board()}", color=CYBER_VOID_WARNING, footer="TSUKINA • GAMES")
            else:
                self.turn = 1 - self.turn
                embed = cyber_embed("Connect Four", f"Turn: <@{self.players[self.turn]}>\n\n{self.render_board()}", color=CYBER_VOID_ACCENT, footer="TSUKINA • GAMES")
            await interaction.response.edit_message(embed=embed, view=self)


class QuizButton(discord.ui.Button["QuizView"]):
    def __init__(self, idx: int, label: str) -> None:
        super().__init__(label=label[:80], style=discord.ButtonStyle.primary)
        self.idx = idx

    async def callback(self, interaction: discord.Interaction) -> None:
        assert self.view is not None
        await self.view.answer(interaction, self.idx)


class QuizView(_BaseGameView):
    def __init__(self, user_id: int, question: str, options: tuple[str, ...], correct_idx: int, explanation: str) -> None:
        super().__init__({user_id}, timeout=45.0)
        self.question = question
        self.options = options
        self.correct_idx = correct_idx
        self.explanation = explanation
        for i, opt in enumerate(options):
            self.add_item(QuizButton(i, opt))

    async def answer(self, interaction: discord.Interaction, idx: int) -> None:
        async with self.lock:
            if self.finished:
                await interaction.response.send_message("Already answered.", ephemeral=True)
                return
            self.finished = True
            self.disable_all()
            ok = idx == self.correct_idx
            title = "Correct!" if ok else "Incorrect"
            color = CYBER_VOID_SUCCESS if ok else CYBER_VOID_WARNING
            embed = cyber_embed(
                title,
                f"**{self.question}**\nAnswer: **{self.options[self.correct_idx]}**\n*{self.explanation}*",
                color=color,
                footer="TSUKINA • GAMES",
            )
            await interaction.response.edit_message(embed=embed, view=self)


class WYRView(discord.ui.View):
    def __init__(self, a: str, b: str) -> None:
        super().__init__(timeout=60.0)
        self.a = a
        self.b = b
        self.votes: dict[int, str] = {}

    @discord.ui.button(label="Option A", style=discord.ButtonStyle.primary)
    async def opt_a(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.votes[interaction.user.id] = "A"
        await self._update(interaction)

    @discord.ui.button(label="Option B", style=discord.ButtonStyle.primary)
    async def opt_b(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.votes[interaction.user.id] = "B"
        await self._update(interaction)

    async def _update(self, interaction: discord.Interaction) -> None:
        a_cnt = sum(1 for v in self.votes.values() if v == "A")
        b_cnt = sum(1 for v in self.votes.values() if v == "B")
        embed = cyber_embed(
            "Would You Rather",
            f"**A:** {self.a} (`{a_cnt}`)\n**B:** {self.b} (`{b_cnt}`)",
            color=CYBER_VOID_PRIMARY,
            footer="TSUKINA • GAMES",
        )
        await interaction.response.edit_message(embed=embed, view=self)


class Games(commands.Cog):
    """Interactive games and challenges."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def _cmd_rps(self, ctx: commands.Context) -> None:
        view = RPSView(ctx.author.id)
        embed = cyber_embed("Rock Paper Scissors", "Choose your move below:", color=CYBER_VOID_PRIMARY, footer="TSUKINA • GAMES")
        view.message = await ctx.send(embed=embed, view=view)

    async def _cmd_tictactoe(self, ctx: commands.Context, opponent: discord.Member) -> None:
        if opponent.id == ctx.author.id or opponent.bot:
            await ctx.send(embed=error_embed("Invalid Opponent", "Choose another human member.", footer="TSUKINA • GAMES"), ephemeral=True)
            return
        view = TicTacToeView(ctx.author.id, opponent.id)
        embed = cyber_embed("Tic-Tac-Toe", f"Turn: {ctx.author.mention} (`X`)", color=CYBER_VOID_ACCENT, footer="TSUKINA • GAMES")
        view.message = await ctx.send(embed=embed, view=view)

    async def _cmd_connect4(self, ctx: commands.Context, opponent: discord.Member) -> None:
        if opponent.id == ctx.author.id or opponent.bot:
            await ctx.send(embed=error_embed("Invalid Opponent", "Choose another human member.", footer="TSUKINA • GAMES"), ephemeral=True)
            return
        view = Connect4View(ctx.author.id, opponent.id)
        embed = cyber_embed("Connect Four", f"Turn: {ctx.author.mention}\n\n{view.render_board()}", color=CYBER_VOID_ACCENT, footer="TSUKINA • GAMES")
        view.message = await ctx.send(embed=embed, view=view)

    async def _cmd_hangman(self, ctx: commands.Context) -> None:
        game = HangmanGame(random.choice(_SFW_WORDS))
        await ctx.send(embed=cyber_embed("Hangman", f"`{game.masked}`\nType a single letter to guess! (60s)", color=CYBER_VOID_PRIMARY, footer="TSUKINA • GAMES"))

        def check(m: discord.Message) -> bool:
            return m.author.id == ctx.author.id and m.channel.id == ctx.channel.id and len(m.content.strip()) == 1

        while not game.won and not game.lost:
            try:
                msg = await self.bot.wait_for("message", check=check, timeout=60.0)
            except asyncio.TimeoutError:
                await ctx.send(embed=error_embed("Hangman Timed Out", f"The word was **{game.word}**.", footer="TSUKINA • GAMES"))
                return
            game.guess(msg.content)
            if game.won:
                await ctx.send(embed=success_embed("Hangman Won!", f"You guessed **{game.word}**!", footer="TSUKINA • GAMES"))
                return
            if game.lost:
                await ctx.send(embed=error_embed("Hangman Lost", f"Out of attempts! The word was **{game.word}**.", footer="TSUKINA • GAMES"))
                return
            await ctx.send(embed=cyber_embed("Hangman", f"`{game.masked}` • Wrong: `{game.wrong}/{game.max_wrong}`", color=CYBER_VOID_ACCENT, footer="TSUKINA • GAMES"))

    async def _cmd_scramble(self, ctx: commands.Context) -> None:
        word = random.choice(_SFW_WORDS)
        chars = list(word)
        random.shuffle(chars)
        scrambled = "".join(chars)
        await ctx.send(embed=cyber_embed("Word Scramble", f"Unscramble: **`{scrambled}`** (30s)", color=CYBER_VOID_PRIMARY, footer="TSUKINA • GAMES"))
        try:
            msg = await self.bot.wait_for("message", check=lambda m: m.author.id == ctx.author.id and m.channel.id == ctx.channel.id, timeout=30.0)
        except asyncio.TimeoutError:
            await ctx.send(embed=error_embed("Time's Up!", f"The word was **{word}**.", footer="TSUKINA • GAMES"))
            return
        if msg.content.strip().lower() == word:
            await ctx.send(embed=success_embed("Correct!", f"You unscrambled **{word}**!", footer="TSUKINA • GAMES"))
        else:
            await ctx.send(embed=error_embed("Incorrect", f"The word was **{word}**.", footer="TSUKINA • GAMES"))

    async def _cmd_quiz(self, ctx: commands.Context, title: str = "Quiz") -> None:
        q, opts, idx, exp = random.choice(_QUIZ_BANK)
        view = QuizView(ctx.author.id, q, opts, idx, exp)
        view.message = await ctx.send(embed=cyber_embed(title, q, color=CYBER_VOID_ACCENT, footer="TSUKINA • GAMES"), view=view)

    async def _cmd_wouldyourather(self, ctx: commands.Context) -> None:
        a, b = random.choice(_WYR_PROMPTS)
        view = WYRView(a, b)
        embed = cyber_embed("Would You Rather", f"**A:** {a} (`0`)\n**B:** {b} (`0`)", color=CYBER_VOID_PRIMARY, footer="TSUKINA • GAMES")
        await ctx.send(embed=embed, view=view)

    async def _cmd_neverhaveiever(self, ctx: commands.Context) -> None:
        prompt = random.choice(_NHIE_PROMPTS)
        await ctx.send(embed=cyber_embed("Never Have I Ever", prompt, color=CYBER_VOID_PRIMARY, footer="TSUKINA • GAMES"))

    async def _cmd_fasttype(self, ctx: commands.Context) -> None:
        sentence = random.choice(_FASTTYPE_SENTENCES)
        await ctx.send(embed=cyber_embed("Fast Type", f"Type this exact sentence (30s):\n`{sentence}`", color=CYBER_VOID_ACCENT, footer="TSUKINA • GAMES"))
        start = time.monotonic()
        try:
            msg = await self.bot.wait_for("message", check=lambda m: m.author.id == ctx.author.id and m.channel.id == ctx.channel.id, timeout=30.0)
        except asyncio.TimeoutError:
            await ctx.send(embed=error_embed("Time's Up!", "You ran out of time.", footer="TSUKINA • GAMES"))
            return
        elapsed = time.monotonic() - start
        if msg.content.strip() == sentence:
            await ctx.send(embed=success_embed("Completed!", f"Exact match in **{elapsed:.2f}s**!", footer="TSUKINA • GAMES"))
        else:
            await ctx.send(embed=error_embed("Mismatch", "Your message did not match the target sentence.", footer="TSUKINA • GAMES"))

    async def _cmd_guessnumber(self, ctx: commands.Context) -> None:
        secret = random.randint(1, 50)
        attempts = 5
        await ctx.send(embed=cyber_embed("Guess the Number", "I picked a number between **1 and 50**. You have **5** attempts (30s each).", color=CYBER_VOID_PRIMARY, footer="TSUKINA • GAMES"))
        for _ in range(attempts):
            try:
                msg = await self.bot.wait_for("message", check=lambda m: m.author.id == ctx.author.id and m.channel.id == ctx.channel.id, timeout=30.0)
            except asyncio.TimeoutError:
                await ctx.send(embed=error_embed("Time's Up!", f"The number was **{secret}**.", footer="TSUKINA • GAMES"))
                return
            try:
                guess = int(msg.content.strip())
            except ValueError:
                await ctx.send(embed=error_embed("Invalid Number", "Please enter a valid integer.", footer="TSUKINA • GAMES"))
                continue
            if guess == secret:
                await ctx.send(embed=success_embed("You Guessed It!", f"The number was **{secret}**!", footer="TSUKINA • GAMES"))
                return
            hint = "Higher!" if guess < secret else "Lower!"
            await ctx.send(embed=cyber_embed("Hint", hint, color=CYBER_VOID_ACCENT, footer="TSUKINA • GAMES"))
        await ctx.send(embed=error_embed("Out of Attempts", f"The number was **{secret}**.", footer="TSUKINA • GAMES"))

    @commands.hybrid_group(name="game", description="Play interactive games and challenges.")
    @commands.guild_only()
    async def game(self, ctx: commands.Context) -> None:
        await ctx.send(
            embed=cyber_embed(
                "Tsukina Games",
                "Use `/game <name>` or prefix commands like `!rps`, `!tictactoe`, `!connect4`, `!hangman`, `!scramble`, `!quiz`, `!trivia`, `!wyr`, `!neverhaveiever`, `!fasttype`, `!guessnumber`.",
                color=CYBER_VOID_PRIMARY,
                footer="TSUKINA • GAMES",
            ),
            ephemeral=True,
        )

    @game.command(name="rps", description="Play Rock Paper Scissors against Tsukina.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=3.0, scope="user")
    async def game_rps(self, ctx: commands.Context) -> None:
        await self._cmd_rps(ctx)

    @game.command(name="tictactoe", description="Play Tic-Tac-Toe with another member.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=10.0, scope="user")
    async def game_tictactoe(self, ctx: commands.Context, opponent: discord.Member) -> None:
        await self._cmd_tictactoe(ctx, opponent)

    @game.command(name="connect4", description="Play Connect Four with another member.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=10.0, scope="user")
    async def game_connect4(self, ctx: commands.Context, opponent: discord.Member) -> None:
        await self._cmd_connect4(ctx, opponent)

    @game.command(name="hangman", description="Play a word-guessing Hangman game.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=10.0, scope="user")
    async def game_hangman(self, ctx: commands.Context) -> None:
        await self._cmd_hangman(ctx)

    @game.command(name="scramble", description="Unscramble a random SFW word.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=10.0, scope="user")
    async def game_scramble(self, ctx: commands.Context) -> None:
        await self._cmd_scramble(ctx)

    @game.command(name="quiz", description="Answer a multiple-choice quiz question.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def game_quiz(self, ctx: commands.Context) -> None:
        await self._cmd_quiz(ctx, "Quiz")

    @game.command(name="trivia", description="Answer a random SFW trivia question.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def game_trivia(self, ctx: commands.Context) -> None:
        await self._cmd_quiz(ctx, "Trivia")

    @game.command(name="wouldyourather", description="Vote on a Would You Rather prompt.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def game_wouldyourather(self, ctx: commands.Context) -> None:
        await self._cmd_wouldyourather(ctx)

    @game.command(name="neverhaveiever", description="Get a random SFW Never Have I Ever prompt.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def game_neverhaveiever(self, ctx: commands.Context) -> None:
        await self._cmd_neverhaveiever(ctx)

    @game.command(name="fasttype", description="Test your typing speed on a short sentence.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=10.0, scope="user")
    async def game_fasttype(self, ctx: commands.Context) -> None:
        await self._cmd_fasttype(ctx)

    @game.command(name="guessnumber", description="Guess a random number between 1 and 50.")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=10.0, scope="user")
    async def game_guessnumber(self, ctx: commands.Context) -> None:
        await self._cmd_guessnumber(ctx)

    # Prefix-only wrappers preserving original !<game> invocation
    @commands.command(name="rps")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=3.0, scope="user")
    async def prefix_rps(self, ctx: commands.Context) -> None:
        await self._cmd_rps(ctx)

    @commands.command(name="tictactoe")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=10.0, scope="user")
    async def prefix_tictactoe(self, ctx: commands.Context, opponent: discord.Member) -> None:
        await self._cmd_tictactoe(ctx, opponent)

    @commands.command(name="connect4")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=10.0, scope="user")
    async def prefix_connect4(self, ctx: commands.Context, opponent: discord.Member) -> None:
        await self._cmd_connect4(ctx, opponent)

    @commands.command(name="hangman")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=10.0, scope="user")
    async def prefix_hangman(self, ctx: commands.Context) -> None:
        await self._cmd_hangman(ctx)

    @commands.command(name="scramble")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=10.0, scope="user")
    async def prefix_scramble(self, ctx: commands.Context) -> None:
        await self._cmd_scramble(ctx)

    @commands.command(name="quiz")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def prefix_quiz(self, ctx: commands.Context) -> None:
        await self._cmd_quiz(ctx, "Quiz")

    @commands.command(name="trivia")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def prefix_trivia(self, ctx: commands.Context) -> None:
        await self._cmd_quiz(ctx, "Trivia")

    @commands.command(name="wouldyourather", aliases=["wyr"])
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def prefix_wouldyourather(self, ctx: commands.Context) -> None:
        await self._cmd_wouldyourather(ctx)

    @commands.command(name="neverhaveiever")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=5.0, scope="user")
    async def prefix_neverhaveiever(self, ctx: commands.Context) -> None:
        await self._cmd_neverhaveiever(ctx)

    @commands.command(name="fasttype")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=10.0, scope="user")
    async def prefix_fasttype(self, ctx: commands.Context) -> None:
        await self._cmd_fasttype(ctx)

    @commands.command(name="guessnumber")
    @commands.guild_only()
    @scoped_cooldown(rate=1, per=10.0, scope="user")
    async def prefix_guessnumber(self, ctx: commands.Context) -> None:
        await self._cmd_guessnumber(ctx)
