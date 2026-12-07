from collections import Counter

import kociemba


FACE_ORDER = "URFDLB"
FACE_COLORS = dict(zip(FACE_ORDER, "WRGYOB"))
COLOR_TO_FACE = {color: face for face, color in FACE_COLORS.items()}
SOLVED = "".join(face * 9 for face in FACE_ORDER)


def cube_to_string(cube):
    facelets = []

    for face in FACE_ORDER:
        rows = cube[face]
        if len(rows) != 3 or any(len(row) != 3 for row in rows):
            raise ValueError(f"Грань {face} должна содержать 3 × 3 клетки.")
        if rows[1][1] != FACE_COLORS[face]:
            raise ValueError(f"Центр грани {face} должен быть {FACE_COLORS[face]}.")

        for row in rows:
            for color in row:
                if color not in COLOR_TO_FACE:
                    raise ValueError(f"На грани {face} есть нераспознанный цвет.")
                facelets.append(COLOR_TO_FACE[color])

    if Counter(facelets) != {face: 9 for face in FACE_ORDER}:
        raise ValueError("Должно быть ровно по девять клеток каждого цвета.")

    return "".join(facelets)


def solve_cube(cube):
    facelets = cube_to_string(cube)
    if facelets == SOLVED:
        return ""
    return kociemba.solve(facelets)
