"""Screen-space transform handles for the selected projected monitor."""
from math import atan2, cos, degrees, hypot, pi, sin
from time import monotonic


class MonitorGizmo:
    circle = tuple((cos(i*pi/32), sin(i*pi/32)) for i in range(65))
    # Axis colors match the inspector's existing transform convention.
    axes = {
        "x": ((1, 0), "#ff756f"),
        "y": ((0, -1), "#77dd91"),
        "depth": ((-.7071, .7071), "#69abff"),
    }
    rotations = {
        "yaw": ((.86, .38), "#77dd91"),
        "pitch": ((.38, .86), "#ff756f"),
        "roll": ((1, 1), "#69abff"),
    }
    names = {"pan": "Pan", "x": "Move · X", "y": "Move · Y", "depth": "Depth · Z",
             "yaw": "Turn · Y", "pitch": "Tilt · X", "roll": "Roll · Z"}

    def __init__(self, canvas, px):
        self.canvas = canvas
        self.px = px
        self.items = {}
        self.buttons = {}
        self.positions = {}
        self.rings = {}
        self.gesture = None
        self.center = None
        self.highlighted = None
        for field, (_, color) in self.rotations.items():
            self.rings[field] = [canvas.create_line(0, 0, 0, 0, fill=ink, width=px(width))
                                 for width, ink in ((7, "#172028"), (3, color))]
        for key, (_, color) in self.axes.items():
            for sign in (-1, 1):
                target = (key, sign)
                # Depth uses a single two-headed control; the four other arrows
                # each get an independent target on the corresponding frame edge.
                button_key = (key, 0) if key == "depth" else target
                if button_key not in self.buttons:
                    self.buttons[button_key] = canvas.create_oval(0, 0, 0, 0, fill="#172028", outline=color, width=px(1))
                self.items[target] = canvas.create_line(0, 0, 0, 0, fill=color, width=px(3),
                    arrow="last", arrowshape=(px(7), px(9), px(3)))
        self.origin = canvas.create_oval(0, 0, 0, 0, fill="#ecf2f5", outline="#172028", width=px(2))
        self.caption_bg = canvas.create_rectangle(0, 0, 0, 0, fill="#172028", outline="", state="hidden")
        self.caption = canvas.create_text(0, 0, fill="#ffffff", font=("Segoe UI", 9), state="hidden")

    def draw(self, center, bounds, viewport, directions=((1, 0), (0, 1))):
        left, top, right, bottom = bounds
        _, _, w, h = viewport
        self.viewport = viewport
        r = self.radius = max(self.px(48), min(self.px(76), min(right-left, bottom-top)*.29))
        b = self.button_radius = self.px(24)
        cx, cy = self.center = (max(r, min(w-r, center[0])), max(r, min(h-r, center[1])))
        gap = self.px(8)
        across, down = directions
        def unit(x, y):
            length = hypot(x, y)
            return (x/length, y/length) if length > 1e-8 else (1., 0.)
        self.frames = {"yaw": unit(*across), "pitch": unit(down[1], -down[0]), "roll": unit(*across)}
        for field, ((rx, ry), _) in self.rotations.items():
            u, v = self.frames[field]
            points = [coord for a, b_ in self.circle for coord in
                      (cx+r*(a*rx*u-b_*ry*v), cy+r*(a*rx*v+b_*ry*u))]
            for item in self.rings[field]:
                self.canvas.coords(item, *points)
                self.canvas.tag_raise(item)
        dot = self.px(5)
        self.canvas.coords(self.origin, cx-dot, cy-dot, cx+dot, cy+dot)
        self.canvas.tag_raise(self.origin)

        # Prefer the outside of each frame edge, falling back inside the output.
        offset = b + gap
        separation = r + b + gap
        def edge(low, high, midpoint, limit, forward):
            outside = high + offset if forward else low - offset
            inside = high - offset if forward else low + offset
            position = outside if b <= outside <= limit-b else inside
            if abs(position-midpoint) < separation:
                position = midpoint + (separation if forward else -separation)
            return max(b, min(limit-b, position))

        lx = edge(left, right, cx, w, False)
        rx = edge(left, right, cx, w, True)
        ty = edge(top, bottom, cy, h, False)
        by = edge(top, bottom, cy, h, True)
        anchors = {("x", -1): (lx, cy), ("x", 1): (rx, cy),
                   ("y", 1): (cx, ty), ("y", -1): (cx, by),
                   ("depth", 0): (lx, cy+2*b+gap)}
        occupied = [(cx, cy, r)]
        for target, (x, y) in anchors.items():
            x, y = max(b, min(w-b, x)), max(b, min(h-b, y))
            # Compact panes and screen boundaries can force edge buttons together.
            # Keep every button clear of the orbit rings and the other arrows.
            if any(hypot(x-u, y-v) < b+s+gap for u, v, s in occupied):
                candidates = [(max(b, min(w-b, cx+distance*cos(a*pi/8))),
                               max(b, min(h-b, cy+distance*sin(a*pi/8))))
                              for distance in (separation, separation*1.5, separation*2) for a in range(16)]
                free = [(u, v) for u, v in candidates
                        if all(hypot(u-px, v-py) >= b+s+gap-1 for px, py, s in occupied)]
                if free:
                    x, y = min(free, key=lambda point: hypot(point[0]-x, point[1]-y))
            occupied.append((x, y, b))
            self.positions[target] = (x, y)
            button = self.buttons[target]
            self.canvas.coords(button, x-b, y-b, x+b, y+b)
            self.canvas.tag_raise(button)
            key, sign = target
            dx, dy = self.axes[key][0]
            for direction in ((-1, 1) if key == "depth" else (sign,)):
                item = self.items[key, direction]
                length = b-gap
                start = 0 if key == "depth" else -length
                self.canvas.coords(item, x+direction*dx*start, y+direction*dy*start,
                                   x+direction*dx*length, y+direction*dy*length)
                self.canvas.tag_raise(item)
        if self.highlighted:
            self.place_caption()

    def hit(self, x, y):
        if self.center is None:
            return None
        for target, (cx, cy) in self.positions.items():
            if hypot(x-cx, y-cy) <= self.button_radius:
                key, sign = target
                if key == "depth":
                    dx, dy = self.axes[key][0]
                    sign = 1 if (x-cx)*dx+(y-cy)*dy >= 0 else -1
                return key, sign
        cx, cy = self.center
        dx, dy = x-cx, y-cy
        distance = hypot(dx, dy)
        if distance <= self.px(10):
            return "pan", 1
        # Pick the nearest visible contour at intersections of the orbit rings.
        # This avoids making the last-drawn ring win every overlapping hit.
        def ring_distance(field):
            rx, ry = self.rotations[field][0]
            u, v = self.frames[field]
            return abs(distance - distance/hypot((dx*u+dy*v)/(self.radius*rx), (dy*u-dx*v)/(self.radius*ry)))
        field = min(self.rotations, key=ring_distance)
        if ring_distance(field) <= self.px(7):
            return field, 1
        return None

    def highlight(self, target):
        if self.highlighted == target:
            return
        if self.highlighted:
            self.style_highlight(self.highlighted, False)
        self.highlighted = target
        if target:
            self.style_highlight(target, True)
            self.canvas.itemconfigure(self.caption, text=self.names[target[0]], state="normal")
            self.canvas.itemconfigure(self.caption_bg, state="normal")
            self.place_caption()
        else:
            for item in (self.caption, self.caption_bg):
                self.canvas.itemconfigure(item, state="hidden")

    def style_highlight(self, target, active):
        field, _ = target
        if field in self.rotations:
            stroke, ink = self.rings[field]
            self.canvas.itemconfigure(stroke, width=self.px(9 if active else 7))
            self.canvas.itemconfigure(ink, width=self.px(5 if active else 3))
        elif field == "pan":
            self.canvas.itemconfigure(self.origin, fill="#ffffff" if active else "#ecf2f5")
        else:
            button = self.buttons[(field, 0) if field == "depth" else target]
            self.canvas.itemconfigure(button, fill="#34434e" if active else "#172028", width=self.px(2 if active else 1))
            self.canvas.itemconfigure(self.items[target], width=self.px(4 if active else 3))

    def place_caption(self):
        field, sign = self.highlighted
        key = (field, 0) if field == "depth" else self.highlighted
        x, y = self.positions.get(key, self.center)
        radius = self.button_radius if key in self.positions else self.radius
        _, _, w, h = self.viewport
        offset = radius + self.px(13)
        self.canvas.coords(self.caption, x, y+offset if y+offset < h-self.px(12) else y-offset)
        l, t, r, b = self.canvas.bbox(self.caption)
        shift = max(0, self.px(6)-l) - max(0, r-w+self.px(6))
        self.canvas.move(self.caption, shift, 0)
        l, t, r, b = self.canvas.bbox(self.caption)
        self.canvas.coords(self.caption_bg, l-self.px(5), t-self.px(2), r+self.px(5), b+self.px(2))
        self.canvas.tag_raise(self.caption_bg)
        self.canvas.tag_raise(self.caption)

    def begin(self, target, x, y, value):
        self.field, self.sign = target
        self.highlight(target)
        self.gesture = (x, y)
        self.pivot = self.center
        self.drag_frame = self.frames.get(self.field, (1, 0))
        self.radii = self.rotations.get(self.field, ((1, 1), None))[0]
        self.last_angle = self.angle(x, y)
        self.value = self.initial = value
        self.dragged = self.repeated = False
        self.next_repeat = monotonic() + .30

    def angle(self, x, y):
        dx, dy = x-self.pivot[0], y-self.pivot[1]
        u, v = self.drag_frame
        return degrees(atan2((dy*u-dx*v)/self.radii[1], (dx*u+dy*v)/self.radii[0]))

    def update(self, x, y, step, *, release=False):
        """Return an absolute field value. Taps and holds only apply to movement arrows."""
        dx, dy = x-self.gesture[0], y-self.gesture[1]
        if not self.dragged and hypot(dx, dy) >= self.px(3):
            self.dragged = True
            if self.repeated:
                self.initial = self.value
        if self.dragged and self.field == "pan":
            self.value = (self.initial[0]+dx*step[0], self.initial[1]+dy*step[1])
        elif self.dragged and self.field in self.rotations:
            angle = self.angle(x, y)
            self.value += (angle-self.last_angle+180) % 360 - 180
            self.last_angle = angle
        elif self.dragged:
            direction = self.axes[self.field][0]
            self.value = self.initial + (dx*direction[0] + dy*direction[1])*step
        elif self.field in self.axes:
            now = monotonic()
            if release and not self.repeated:
                self.value += self.sign*step
            elif not release and now >= self.next_repeat:
                self.value += self.sign*step*self.px(4)
                self.next_repeat = now + .03
                self.repeated = True
        return self.value
