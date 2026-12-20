nithin
lang+ english

# 1. Screen Setup
screen_w = 600
screen_h = 800
game_start(screen_w, screen_h, "Nithin Neon Surge - Addictive Edition", 60)

# 2. Game Variables
game_state = "nithin_splash"  # Consistency: Use lowercase for states
splash_timer = 0
score = 0
high_score = 0
speed = 8.0
lane = 1
frame_count = 0

# Enemies (3 falling blocks)
e1_lane = 0
e1_y = -200
e2_lane = 1
e2_y = -600
e3_lane = 2
e3_y = -1000

key_left_pressed = False
key_right_pressed = False

def reset_game():
    global score, speed, lane, e1_lane, e1_y, e2_lane, e2_y, e3_lane, e3_y
    score = 0
    speed = 8.0
    lane = 1
    e1_lane = nl_randint(0, 2)
    e1_y = -200
    e2_lane = nl_randint(0, 2)
    e2_y = -600
    e3_lane = nl_randint(0, 2)
    e3_y = -1000

# ==========================================
# 3. GAME UPDATE LOGIC (Physics & Controls)
# ==========================================
def update_logic(dt):
    global game_state, score, high_score, speed, lane, frame_count
    global e1_lane, e1_y, e2_lane, e2_y, e3_lane, e3_y
    global key_left_pressed, key_right_pressed
    global splash_timer

    frame_count = frame_count + 1

    # --- SPLASH SCREEN LOGIC (Fixed state name check) ---
    yadi game_state == "nithin_splash":
        splash_timer = splash_timer + 1
        yadi splash_timer > 180:  # 60 FPS * 3 seconds = 180 frames
            game_state = "menu"

    yadi game_state == "playing":
        
        # --- INPUT LOGIC (Lane Switching with Debounce) ---
        yadi game_key("left") or game_key("a"):
            yadi key_left_pressed == False:
                lane = lane - 1
                yadi lane < 0:
                    lane = 0
                key_left_pressed = True
        kadu:
            key_left_pressed = False

        yadi game_key("right") or game_key("d"):
            yadi key_right_pressed == False:
                lane = lane + 1
                yadi lane > 2:
                    lane = 2
                key_right_pressed = True
        kadu:
            key_right_pressed = False

        # --- PHYSICS ---
        speed = speed + 0.005 # Game gets progressively faster!
        e1_y = e1_y + speed
        e2_y = e2_y + speed
        e3_y = e3_y + speed

        # --- RECYCLE ENEMIES ---
        yadi e1_y > screen_h:
            e1_y = -100
            e1_lane = nl_randint(0, 2)
            score = score + 1

        yadi e2_y > screen_h:
            e2_y = -100
            e2_lane = nl_randint(0, 2)
            score = score + 1

        yadi e3_y > screen_h:
            e3_y = -100
            e3_lane = nl_randint(0, 2)
            score = score + 1

        # --- COLLISION LOGIC ---
        player_x = 100 + (lane * 200)
        player_y = 650
        p_w = 40
        p_h = 40
        
        ex1 = 100 + (e1_lane * 200)
        ex2 = 100 + (e2_lane * 200)
        ex3 = 100 + (e3_lane * 200)
        e_w = 60
        e_h = 60

        p_rect = (int(player_x) - 20, int(player_y) - 20, p_w, p_h)
        r1 = (int(ex1) - 30, int(e1_y) - 30, e_w, e_h)
        r2 = (int(ex2) - 30, int(e2_y) - 30, e_w, e_h)
        r3 = (int(ex3) - 30, int(e3_y) - 30, e_w, e_h)

        is_hit = False
        yadi game_collide(p_rect, r1): 
            is_hit = True
        yadi game_collide(p_rect, r2): 
            is_hit = True
        yadi game_collide(p_rect, r3): 
            is_hit = True

        yadi is_hit:
            yadi score > high_score:
                high_score = score
            game_state = "gameover"

# ==========================================
# 4. GAME DRAW LOGIC (Graphics)
# ==========================================
def draw_logic():
    global game_state, score, high_score, speed, lane, frame_count
    global e1_lane, e1_y, e2_lane, e2_y, e3_lane, e3_y

    game_clear("#050510") # Deep void background

    # Starfield Effect
    current_speed = speed yadi game_state == "playing" kadu 2.0
    offset1 = int((frame_count * current_speed * 1.5) % 800)
    offset2 = int((frame_count * current_speed * 2.0) % 800)
    game_draw("circle", 150, offset1, radius=2, color="#444488")
    game_draw("circle", 350, offset2, radius=3, color="#6666aa")
    game_draw("circle", 550, offset1, radius=1, color="#333366")

    yadi game_state == "nithin_splash":
        # Cinematic Nithin GAMES Intro
        game_draw("circle", 300, 350, radius=120, color="#002233")
        draw_text("Nithin GAMES", 145, 310, 75, "cyan")
        draw_text("Created using NithinLang", 150, 400, 35, "white")

    yadi game_state == "menu":
        draw_text("NEON SURGE", 110, 200, 80, "cyan")
        draw_text("High Speed Addictive Dodging", 100, 300, 35, "white")
        draw_text("Use LEFT / RIGHT to switch lanes", 95, 380, 30, "grey")
        
        button("START SURGE", 180, 500, 240, 60)
        yadi button_clicked("START SURGE"):
            reset_game()
            game_state = "playing"

    yadi game_state == "playing":
        game_draw("rect", 198, 0, width=4, height=800, color="#111122")
        game_draw("rect", 398, 0, width=4, height=800, color="#111122")

        player_x = 100 + (lane * 200)
        player_y = 650

        game_draw("circle", int(player_x), int(player_y), radius=35, color="#005555")
        game_draw("circle", int(player_x), int(player_y), radius=25, color="cyan")
        game_draw("circle", int(player_x), int(player_y), radius=10, color="white")

        # Hazards
        ex1 = 100 + (e1_lane * 200)
        game_draw("rect", int(ex1) - 45, int(e1_y) - 45, width=90, height=90, color="#660022")
        game_draw("rect", int(ex1) - 35, int(e1_y) - 35, width=70, height=70, color="#ff0055")
        
        ex2 = 100 + (e2_lane * 200)
        game_draw("rect", int(ex2) - 45, int(e2_y) - 45, width=90, height=90, color="#660022")
        game_draw("rect", int(ex2) - 35, int(e2_y) - 35, width=70, height=70, color="#ff0055")

        ex3 = 100 + (e3_lane * 200)
        game_draw("rect", int(ex3) - 45, int(e3_y) - 45, width=90, height=90, color="#660022")
        game_draw("rect", int(ex3) - 35, int(e3_y) - 35, width=70, height=70, color="#ff0055")

        draw_text(str(score), 280, 50, 80, "white")
        draw_text("SPD: " + str(int(speed * 10)), 20, 20, 30, "cyan")

    yadi game_state == "gameover":
        draw_text("SYSTEM CRASHED", 70, 200, 70, "#ff0055")
        draw_text("Score: " + str(score), 220, 300, 50, "white")
        draw_text("High Score: " + str(high_score), 180, 380, 45, "yellow")

        button("REBOOT SURGE", 180, 500, 240, 60)
        yadi button_clicked("REBOOT SURGE"):
            reset_game()
            game_state = "playing"

# ==========================================
# 5. START HARDWARE ENGINE
# ==========================================
game_loop(update_logic, draw_logic)

end nithin