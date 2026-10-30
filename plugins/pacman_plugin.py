import random

class PacmanPlugin:
    """A terminal-style Pac-Man game plugin for Sepian."""
    def __init__(self):
        self.width = 20
        self.height = 10
        self.pacman_pos = [1, 1]
        self.ghosts = [[8, 8], [1, 8], [8, 1]]
        self.score = 0
        self.game_over = False
        self.board = self._generate_board()

    def _generate_board(self):
        board = []
        for y in range(self.height):
            row = []
            for x in range(self.width):
                if x == 0 or x == self.width-1 or y == 0 or y == self.height-1:
                    row.append('#') # Walls
                elif random.random() < 0.2:
                    row.append('#') # Random obstacles
                else:
                    row.append('.') # Pellets
            board.append(row)
        # Ensure start position is clear
        board[1][1] = '.'
        return board

    def display(self):
        display_board = [row[:] for row in self.board]
        # Place Pacman
        display_board[self.pacman_pos[1]][self.pacman_pos[0]] = 'P'
        # Place Ghosts
        for gx, gy in self.ghosts:
            display_board[gy][gx] = 'G'
        
        output = f"Score: {self.score}\n"
        output += " " + "-" * self.width + "\n"
        for row in display_board:
            output += "|" + "".join(row) + "|\n"
        output += " " + "-" * self.width
        return output

    def move(self, direction):
        dx, dy = 0, 0
        if direction == 'w': dy = -1
        elif direction == 's': dy = 1
        elif direction == 'a': dx = -1
        elif direction == 'd': dx = 1
        else: return "Invalid move! Use w, a, s, d."

        new_x = self.pacman_pos[0] + dx
        new_y = self.pacman_pos[1] + dy

        if 0 <= new_x < self.width and 0 <= new_y < self.height:
            if self.board[new_y][new_x] != '#':
                self.pacman_pos = [new_x, new_y]
                if self.board[new_y][new_x] == '.':
                    self.score += 10
                    self.board[new_y][new_x] = ' '
            else:
                return "Ouch! You hit a wall."
        
        self._move_ghosts()
        self._check_collisions()
        
        if self.game_over:
            return "GAME OVER! A ghost caught you!"
        return "Moved!"

    def _move_ghosts(self):
        for i in range(len(self.ghosts)):
            gx, gy = self.ghosts[i]
            # Simple AI: move randomly
            move = random.choice([(0,1), (0,-1), (1,0), (-1,0)])
            nx, ny = gx + move[0], gy + move[1]
            if 0 <= nx < self.width and 0 <= ny < self.height and self.board[ny][nx] != '#':
                self.ghosts[i] = [nx, ny]

    def _check_collisions(self):
        if self.pacman_pos in self.ghosts:
            self.game_over = True

if __name__ == "__main__":
    game = PacmanPlugin()
    print(game.display())
