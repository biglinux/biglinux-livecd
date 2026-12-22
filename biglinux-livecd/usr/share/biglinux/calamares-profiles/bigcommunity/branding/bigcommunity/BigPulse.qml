pragma ComponentBehavior: Bound
pragma FunctionSignatureBehavior: Enforced

import QtQuick
import QtCore
import "i18n.js" as I18n

// The Pulse game from Android (https://pulse.talesam.org), with its look, rules
// and texts, laid out for the wide page Calamares shows while it installs.
//
// Calamares draws QML on the processor. What keeps still is painted once into a
// Canvas, whose image is then only copied under what moves. A Shape, or a layer,
// would be drawn again over its whole area on every frame.

Rectangle {
    id: root

    implicitWidth: 826
    implicitHeight: 546
    focus: true
    color: windowPalette.window

    Accessible.role: Accessible.Pane
    Accessible.name: "Pulse"
    Accessible.description: root.tr("Click, or press T or Space, to play")

    readonly property string localeKey:
        Qt.locale().name + "|" + qsTr("__biglinux_language_marker__")

    function tr(source: string): string {
        return I18n.translate(source, root.localeKey);
    }

    SystemPalette {
        id: windowPalette
        colorGroup: SystemPalette.Active
    }

    FontLoader {
        id: rubik
        source: "fonts/Rubik-Bold.ttf"
    }

    // ---- Rules, the same as on Android ----
    readonly property int normalZone: 0
    readonly property int goldZone: 1
    readonly property int doubleZone: 2
    readonly property int ghostZone: 3
    readonly property int shieldZone: 4

    readonly property var shapeSides: [96, 6, 5, 4, 3]
    readonly property int shapeChangeEvery: 8
    readonly property int hitsPerPhase: 40
    readonly property real startLaps: 0.5
    readonly property real maxLaps: 1.0 / 0.6
    readonly property real lapsGrowth: 1.015
    readonly property real phaseSpeedStep: 1.15
    readonly property real phaseZoneStepDeg: 3.0
    readonly property int phaseBonusOrbs: 50
    readonly property real zoneStartDeg: 32.0
    readonly property real zoneMinDeg: 13.0
    readonly property real zoneShrinkPerHit: 0.18
    readonly property real tapGraceSec: 0.035
    readonly property real perfectFraction: 0.28
    readonly property int maxMultiplier: 9
    readonly property int specialAfter: 8
    readonly property real ghostVisibleSec: 0.6

    // The start screen stops moving after this long, leaving the processor to
    // the installation.
    readonly property real menuMotionSec: 30
    readonly property real menuLaps: 0.12

    readonly property color colText: "#e6edf3"
    readonly property color colDim: "#909ca8"
    readonly property color colAccent: "#00e5ff"
    readonly property color colGold: "#ffc857"
    readonly property color colDouble: "#4ade80"
    readonly property color colGhost: "#b57bff"
    readonly property color colShield: "#7dd3fc"
    readonly property color colMiss: "#ff5570"

    // ---- Layout: positions and sizes are in the units of the Android design ----
    // Lines up with the sidebar panel, which starts 11 pixels down.
    readonly property int panelTopMargin: 11
    readonly property int panelRadius: 12
    readonly property real unit: Math.max(0, Math.min((height - panelTopMargin) / 860,
                                                      width / 720))
    readonly property real centerX: width * 0.5
    readonly property real centerY: panelTopMargin + (menu ? 432 : 380) * unit
    readonly property real hudY: panelTopMargin + 28 * unit

    // ---- State ----
    property bool slideshowActive: true
    property bool playing: false
    property bool gameOver: false
    readonly property bool menu: !playing && !gameOver
    property int score: 0
    property int best: 0
    property bool newBest: false
    property int orbs: 0
    property int runOrbs: 0
    property int phase: 1
    property int perfectStreak: 0
    readonly property int multiplier: Math.min(1 + perfectStreak, maxMultiplier)
    property bool shield: false
    property real laps: startLaps
    property int direction: 1
    property int shapeIndex: 0
    property real pointerS: 0
    property real zoneHalfS: 0
    property var targets: []
    property int targetIndex: 0
    property int targetType: 0
    property real ghostRemaining: 0
    property real menuRemaining: menuMotionSec
    property real overSinceMs: 0
    property string missText: ""
    property real flash: 0
    property real shake: 0

    readonly property bool needsFrames: slideshowActive
                                        && (playing
                                            || (menu && menuRemaining > 0)
                                            || burstRemaining > 0
                                            || feedback.opacity > 0
                                            || flash > 0
                                            || shake > 0)

    Settings {
        category: "BigPulse"
        property alias best: root.best
        property alias orbs: root.orbs
    }

    // ---- Regular polygon walked along its perimeter ----
    property var vertices: []
    property real sideLength: 1
    property real perimeter: 1

    function positiveModulo(value: real, modulus: real): real {
        return ((value % modulus) + modulus) % modulus;
    }

    function polygon(sides: int, radius: real): var {
        const points = [];
        for (let i = 0; i < sides; ++i) {
            const angle = -Math.PI * 0.5 + i / sides * Math.PI * 2;
            points.push(Qt.point(root.centerX + Math.cos(angle) * radius,
                                 root.centerY + Math.sin(angle) * radius));
        }
        return points;
    }

    // Positions along the path keep their share of it, so that neither a new
    // shape nor a new window size makes the marker jump.
    function buildPath(): void {
        // A page not laid out yet has no size, and the shares would be lost.
        if (root.unit === 0)
            return;
        const previous = root.perimeter;
        const points = root.polygon(root.menu ? 6 : root.shapeSides[root.shapeIndex],
                                    (root.menu ? 250 : 260) * root.unit);
        root.vertices = points;
        root.sideLength = Math.hypot(points[1].x - points[0].x,
                                     points[1].y - points[0].y);
        root.perimeter = root.sideLength * points.length;
        const ratio = root.perimeter / previous;
        root.pointerS *= ratio;
        root.targets = root.targets.map(center => center * ratio);
        root.updateZoneSize();
        shapeCanvas.requestPaint();
        flashCanvas.requestPaint();
        zoneCanvas.requestPaint();
        root.placePointer();
    }

    function pointAt(position: real): point {
        const along = root.positiveModulo(position, root.perimeter)
                      / root.sideLength;
        const side = Math.min(Math.floor(along), root.vertices.length - 1);
        const from = root.vertices[side];
        const to = root.vertices[(side + 1) % root.vertices.length];
        return Qt.point(from.x + (to.x - from.x) * (along - side),
                        from.y + (to.y - from.y) * (along - side));
    }

    function distanceOnPath(a: real, b: real): real {
        const distance = root.positiveModulo(a - b, root.perimeter);
        return Math.min(distance, root.perimeter - distance);
    }

    function placePointer(): void {
        const side = Math.min(Math.floor(root.positiveModulo(root.pointerS,
                                                             root.perimeter)
                                         / root.sideLength),
                              root.vertices.length - 1);
        const from = root.vertices[side];
        const to = root.vertices[(side + 1) % root.vertices.length];
        const position = root.pointAt(root.pointerS);
        pointer.x = position.x;
        pointer.y = position.y;
        pointer.rotation = Math.atan2(to.y - from.y, to.x - from.x)
                           * 180 / Math.PI;
    }

    function traceShape(context: var, points: var): void {
        context.beginPath();
        for (const point of points)
            context.lineTo(point.x, point.y);
        context.closePath();
        context.lineJoin = "round";
    }

    // Real polygon corners are part of the path, so a zone never cuts one.
    function traceZone(context: var, center: real, half: real): void {
        const end = center + half;
        let position = center - half;
        context.beginPath();
        while (position < end) {
            const point = root.pointAt(position);
            context.lineTo(point.x, point.y);
            position = (Math.floor(position / root.sideLength + 0.000001) + 1)
                       * root.sideLength;
        }
        const last = root.pointAt(end);
        context.lineTo(last.x, last.y);
        context.lineJoin = "round";
    }

    // ---- Targets ----
    function zoneColor(type: int): color {
        switch (type) {
        case root.goldZone: return root.colGold;
        case root.doubleZone: return root.colDouble;
        case root.ghostZone: return root.colGhost;
        case root.shieldZone: return root.colShield;
        default: return root.colAccent;
        }
    }

    function shapeName(index: int): string {
        switch (index) {
        case 0: return root.tr("CIRCLE");
        case 1: return root.tr("HEXAGON");
        case 2: return root.tr("PENTAGON");
        case 3: return root.tr("SQUARE");
        default: return root.tr("TRIANGLE");
        }
    }

    function updateZoneSize(): void {
        const degrees = root.zoneStartDeg
                        - root.phaseZoneStepDeg * (root.phase - 1)
                        - (root.score % root.hitsPerPhase) * root.zoneShrinkPerHit;
        root.zoneHalfS = root.perimeter
                         * Math.max(root.zoneMinDeg, degrees) / 720;
    }

    function spawnTargets(): void {
        let type = root.normalZone;
        if (root.score >= root.specialAfter) {
            const random = Math.random();
            if (random < 0.12)
                type = root.goldZone;
            else if (random < 0.20 && root.score >= 14)
                type = root.doubleZone;
            else if (random < 0.28 && root.score >= 22)
                type = root.ghostZone;
            else if (random < 0.34 && !root.shield && root.score >= 10)
                type = root.shieldZone;
        }
        const ahead = root.direction * root.perimeter;
        const first = root.pointerS + ahead * (0.35 + Math.random() * 0.30);
        root.targetIndex = 0;
        root.targetType = type;
        root.targets = type === root.doubleZone
                ? [first, first + ahead * (0.20 + Math.random() * 0.15)]
                : [first];
        root.ghostRemaining = type === root.ghostZone ? root.ghostVisibleSec : 0;
        zoneCanvas.requestPaint();
    }

    // How far from the center a tap still counts: a little past the drawn zone,
    // by the time a person and a screen take to react.
    function tolerance(): real {
        return root.zoneHalfS + root.perimeter * root.laps * root.tapGraceSec;
    }

    // ---- Effects ----
    property var particleVelocities: []
    property int burstCount: 0
    property real burstRemaining: 0
    property real burstSec: 1

    function burst(particleColor: color, count: int, minimumSpeed: real,
                   maximumSpeed: real, seconds: real): void {
        const origin = root.pointAt(root.pointerS);
        const velocities = [];
        for (let i = 0; i < particles.count; ++i) {
            const particle = particles.itemAt(i) as Rectangle;
            particle.visible = i < count;
            if (i >= count)
                continue;
            const angle = Math.random() * Math.PI * 2;
            const speed = (minimumSpeed + Math.random()
                           * (maximumSpeed - minimumSpeed)) * root.unit;
            velocities.push(Qt.point(Math.cos(angle) * speed,
                                     Math.sin(angle) * speed));
            particle.x = origin.x - particle.width * 0.5;
            particle.y = origin.y - particle.height * 0.5;
            particle.color = particleColor;
        }
        root.particleVelocities = velocities;
        root.burstCount = count;
        root.burstSec = seconds;
        root.burstRemaining = seconds;
    }

    function moveParticles(delta: real): void {
        root.burstRemaining = Math.max(root.burstRemaining - delta, 0);
        const left = root.burstRemaining / root.burstSec;
        for (let i = 0; i < root.burstCount; ++i) {
            const particle = particles.itemAt(i);
            const velocity = root.particleVelocities[i];
            // They slow down to about three quarters of their speed.
            const travel = delta * (0.75 + 0.25 * left);
            particle.x += velocity.x * travel;
            particle.y += velocity.y * travel;
            particle.opacity = Math.min(left * 1.9, 1);
            particle.visible = left > 0;
        }
    }

    function showFeedback(message: string, messageColor: color): void {
        feedback.text = message;
        feedback.color = messageColor;
        feedback.opacity = 1;
    }

    // ---- A run ----
    function startRun(): void {
        root.score = 0;
        root.runOrbs = 0;
        root.phase = 1;
        root.perfectStreak = 0;
        root.shield = false;
        root.newBest = false;
        root.laps = root.startLaps;
        root.direction = 1;
        root.flash = 0;
        root.shake = 0;
        feedback.opacity = 0;
        root.shapeIndex = 0;
        root.gameOver = false;
        root.playing = true;
        root.buildPath();
        root.pointerS = Math.random() * root.perimeter;
        root.spawnTargets();
        root.placePointer();
    }

    function tap(): void {
        if (root.playing)
            root.hitOrMiss();
        // A tap meant for the run that just ended does not start another.
        else if (root.menu || Date.now() - root.overSinceMs > 700)
            root.startRun();
    }

    function hitOrMiss(): void {
        const distance = root.distanceOnPath(root.pointerS,
                                             root.targets[root.targetIndex]);
        if (distance > root.tolerance()) {
            const seconds = (distance - root.zoneHalfS)
                            / (root.perimeter * root.laps);
            root.lose((seconds < 0.06 ? root.tr("SO CLOSE! %1s OFF")
                                      : root.tr("MISSED BY %1s"))
                      .arg(seconds.toFixed(2)));
        } else if (root.targetIndex < root.targets.length - 1) {
            ++root.targetIndex;
            root.burst(root.colAccent, 24, 120, 320, 0.5);
            root.showFeedback("1/2", root.colDouble);
            zoneCanvas.requestPaint();
        } else {
            root.scoreHit(distance);
        }
    }

    function scoreHit(distance: real): void {
        const perfect = distance <= root.zoneHalfS * root.perfectFraction;
        const golden = root.targetType === root.goldZone;
        ++root.score;
        root.perfectStreak = perfect ? root.perfectStreak + 1 : 0;
        const gain = (1 + Math.floor(Math.random() * 3)) * root.multiplier
                     * (golden ? 3 : 1);
        root.runOrbs += gain;
        root.laps = Math.min(root.laps * root.lapsGrowth, root.maxLaps);
        root.direction *= -1;
        root.flash = 1;

        if (perfect) {
            root.burst(root.colGold, 48, 180, 460, 0.7);
            root.shake = 7;
            root.showFeedback(root.tr("PERFECT! ×%1").arg(root.multiplier),
                              root.colGold);
        } else {
            root.burst(root.colAccent, 24, 120, 320, 0.5);
            if (golden)
                root.showFeedback("+" + gain + " ◇", root.colGold);
        }

        if (root.targetType === root.shieldZone) {
            root.shield = true;
            root.showFeedback(root.tr("SHIELD"), root.colShield);
        }

        if (root.score % root.shapeChangeEvery === 0) {
            root.shapeIndex = (root.shapeIndex + 1) % root.shapeSides.length;
            root.buildPath();
            root.showFeedback(root.tr("NEW SHAPE: %1")
                              .arg(root.shapeName(root.shapeIndex)),
                              root.colAccent);
        }

        if (root.score % root.hitsPerPhase === 0) {
            const bonus = root.phaseBonusOrbs * root.phase;
            ++root.phase;
            root.runOrbs += bonus;
            root.laps = Math.min(root.startLaps
                                 * Math.pow(root.phaseSpeedStep, root.phase - 1),
                                 root.maxLaps);
            root.shake = 10;
            root.burst(root.colGold, 48, 180, 460, 0.7);
            root.showFeedback(root.tr("PHASE %1").arg(root.phase)
                              + "! +" + bonus + " ◇", root.colGold);
        }

        root.updateZoneSize();
        root.spawnTargets();
    }

    function lose(reason: string): void {
        if (root.shield) {
            root.shield = false;
            root.showFeedback(root.tr("SHIELD"), root.colShield);
            root.spawnTargets();
            return;
        }
        root.missText = reason;
        root.orbs += root.runOrbs;
        root.newBest = root.score > root.best;
        if (root.newBest)
            root.best = root.score;
        root.overSinceMs = Date.now();
        root.gameOver = true;
        root.playing = false;
    }

    // ---- Frames ----
    function processFrame(delta: real): void {
        if (root.menu) {
            root.menuRemaining -= delta;
            root.pointerS += root.perimeter * root.menuLaps * delta;
            root.placePointer();
        } else if (root.playing) {
            root.movePointer(delta);
        }

        if (root.flash > 0)
            root.flash = Math.max(root.flash - delta * 4, 0);
        if (root.ghostRemaining > 0)
            root.ghostRemaining = Math.max(root.ghostRemaining - delta, 0);
        if (feedback.opacity > 0)
            feedback.opacity = Math.max(feedback.opacity - delta * 1.6, 0);
        if (root.burstRemaining > 0)
            root.moveParticles(delta);
        if (root.shake > 0) {
            const next = root.shake * (1 - Math.min(delta * 10, 1));
            root.shake = next > 0.1 ? next : 0;
            const reach = root.shake * root.unit;
            scene.x = (Math.random() * 2 - 1) * reach;
            scene.y = (Math.random() * 2 - 1) * reach;
        }
    }

    function movePointer(delta: real): void {
        const travel = root.perimeter * root.laps * delta;
        const exit = root.targets[root.targetIndex]
                     + root.direction * root.tolerance();
        // Measured along the way, so a slow frame cannot jump over the target.
        const toExit = root.positiveModulo((exit - root.pointerS) * root.direction,
                                           root.perimeter);
        root.pointerS = root.positiveModulo(root.pointerS
                                            + travel * root.direction,
                                            root.perimeter);
        root.placePointer();
        if (toExit <= travel)
            root.lose(root.tr("PASSED RIGHT THROUGH"));
    }

    FrameAnimation {
        id: frames
        running: root.visible && root.needsFrames && root.vertices.length > 0
        onTriggered: root.processFrame(Math.min(frames.frameTime, 0.05))
    }

    Component.onCompleted: root.buildPath()

    // The page is resized once per dimension; one rebuild serves both.
    onUnitChanged: Qt.callLater(root.buildPath)
    onCenterXChanged: Qt.callLater(root.buildPath)
    onCenterYChanged: Qt.callLater(root.buildPath)

    // ---- Input ----
    Keys.onPressed: (event) => {
        if (event.key === Qt.Key_Space || event.key === Qt.Key_T) {
            if (!event.isAutoRepeat)
                root.tap();
            event.accepted = true;
        }
    }

    // Calamares slideshow API 2 calls these when the slideshow is shown and left.
    // It asks for a QVariant back, which a declared return type would refuse.
    function onActivate() {
        root.slideshowActive = true;
        root.menuRemaining = root.menuMotionSec;
        root.forceActiveFocus();
    }

    function onLeave() {
        root.slideshowActive = false;
    }

    TapHandler {
        id: tapHandler
        gesturePolicy: TapHandler.WithinBounds
        onPressedChanged: {
            if (tapHandler.pressed) {
                root.forceActiveFocus();
                root.tap();
            }
        }
    }

    // ---- Background ----
    Canvas {
        id: backgroundCanvas
        anchors.fill: parent
        onPaint: {
            const context = backgroundCanvas.getContext("2d");
            const top = root.panelTopMargin;
            context.reset();
            const gradient = context.createLinearGradient(0, top, 0, height);
            gradient.addColorStop(0, "#0b0e14");
            gradient.addColorStop(0.5, "#0d1117");
            gradient.addColorStop(1, "#10161f");
            context.fillStyle = gradient;
            context.roundedRect(0, top, width, height - top,
                                root.panelRadius, root.panelRadius);
            context.fill();
        }
    }

    // ---- Field ----
    // As small as what it shows: the flash and the shake repaint all of it.
    component FieldCanvas: Canvas {
        id: fieldCanvas
        readonly property int reach: Math.ceil(310 * root.unit)
        x: Math.round(root.centerX) - reach
        y: Math.round(root.centerY) - reach
        width: reach * 2
        height: reach * 2

        function clearedContext(): var {
            const context = fieldCanvas.getContext("2d");
            context.reset();
            context.translate(-fieldCanvas.x, -fieldCanvas.y);
            return context;
        }
    }

    Item {
        id: scene
        width: parent.width
        height: parent.height

        FieldCanvas {
            id: shapeCanvas
            // The ring of a shielded run leans toward the color of the shield.
            readonly property color ringColor: root.shield
                ? Qt.rgba(0.70, 0.88, 0.97, 0.68)
                : Qt.alpha(root.colText, root.menu ? 0.14 : 0.35)
            onRingColorChanged: shapeCanvas.requestPaint()
            onPaint: {
                const context = shapeCanvas.clearedContext();
                if (root.menu) {
                    root.traceShape(context, root.polygon(6, 300 * root.unit));
                    context.strokeStyle = Qt.alpha(root.colAccent, 0.06);
                    context.lineWidth = 2;
                    context.stroke();
                }
                root.traceShape(context, root.vertices);
                context.strokeStyle = shapeCanvas.ringColor;
                context.lineWidth = (root.menu ? 6 : 8) * root.unit;
                context.stroke();
            }
        }

        FieldCanvas {
            id: flashCanvas
            visible: root.flash > 0
            opacity: root.flash
            onPaint: {
                const context = flashCanvas.clearedContext();
                root.traceShape(context, root.vertices);
                context.strokeStyle = "white";
                context.lineWidth = 8 * root.unit;
                context.stroke();
            }
        }

        FieldCanvas {
            id: zoneCanvas
            visible: root.menu || (root.playing
                                   && (root.targetType !== root.ghostZone
                                       || root.ghostRemaining > 0))
            onPaint: {
                if (root.vertices.length === 0)
                    return;
                const context = zoneCanvas.clearedContext();
                if (root.menu) {
                    root.traceZone(context, root.perimeter * 0.125,
                                   root.perimeter * 0.04);
                    context.strokeStyle = Qt.alpha(root.colAccent, 0.45);
                    context.lineWidth = 12 * root.unit;
                    context.stroke();
                    return;
                }
                const color = root.zoneColor(root.targetType);
                for (let i = 0; i < root.targets.length; ++i) {
                    const strength = i < root.targetIndex ? 0.25 : 1;
                    root.traceZone(context, root.targets[i], root.zoneHalfS);
                    context.strokeStyle = Qt.alpha(color, 0.28 * strength);
                    context.lineWidth = 34 * root.unit;
                    context.stroke();
                    context.strokeStyle = Qt.alpha(color, strength);
                    context.lineWidth = 16 * root.unit;
                    context.stroke();
                }
            }
        }

        Repeater {
            id: particles
            model: 48
            delegate: Rectangle {
                required property int index
                width: (2 + index % 4) * Math.max(root.unit, 0.75)
                height: width
                visible: false
            }
        }

        Item {
            id: pointer
            readonly property color tint: root.gameOver ? root.colMiss
                                                        : root.colText
            opacity: root.menu ? 0.5 : 1
            Rectangle {
                anchors.centerIn: parent
                width: (root.menu ? 6 : 8) * root.unit
                height: (root.menu ? 36 : 52) * root.unit
                color: pointer.tint
            }
            Rectangle {
                anchors.centerIn: parent
                width: (root.menu ? 10 : 14) * root.unit
                height: width
                radius: width * 0.5
                color: pointer.tint
            }
        }
    }

    // Particles and the shake stay inside the panel.
    Rectangle {
        width: parent.width
        height: root.panelTopMargin
        color: root.color
    }

    // ---- Texts ----
    component GameText: Text {
        property real size: 28
        textFormat: Text.PlainText
        font.family: rubik.font.family
        font.weight: Font.Bold
        font.pixelSize: Math.max(12, Math.round(size * root.unit))
    }
    // Centered on a height given from the center of the field.
    component FieldText: GameText {
        property real offset: 0
        anchors.horizontalCenter: parent.horizontalCenter
        y: root.centerY + offset * root.unit - height * 0.5
    }

    GameText {
        x: 24
        y: root.hudY - height * 0.5
        visible: root.shield && root.playing
        text: root.tr("SHIELD")
        color: root.colShield
        size: 26
    }
    GameText {
        anchors.horizontalCenter: parent.horizontalCenter
        y: root.hudY - height * 0.5
        visible: !root.menu
        text: (root.newBest ? root.tr("BEST %1 — NEW!") : root.tr("BEST %1"))
              .arg(root.best)
        color: root.colDim
    }
    GameText {
        x: 24
        y: root.hudY - height * 0.5
        visible: root.menu
        text: root.tr("BEST %1").arg(root.best)
        color: root.colDim
    }
    GameText {
        anchors.right: parent.right
        anchors.rightMargin: 24
        y: root.hudY - height * 0.5
        text: "◇ " + root.orbs + " " + root.tr("ORBS")
        color: root.colGold
    }

    FieldText {
        id: feedback
        offset: -308
        opacity: 0
        size: 44
    }
    FieldText {
        visible: !root.menu
        offset: -15
        text: root.score
        color: root.colText
        size: 120
    }
    FieldText {
        visible: root.playing && root.multiplier > 1
        offset: 92
        text: "×" + root.multiplier
        color: root.colGold
        size: 46
    }
    FieldText {
        visible: !root.menu && root.phase > 1
        offset: 146
        text: root.tr("PHASE %1").arg(root.phase)
        color: root.colDim
    }

    // ---- Start screen ----
    FieldText {
        visible: root.menu
        offset: -372
        text: "PULSE"
        color: root.colText
        size: 104
    }
    FieldText {
        visible: root.menu
        offset: -289
        text: root.tr("ONE TAP. PERFECT TIMING.")
        color: root.colDim
        size: 24
    }
    Rectangle {
        visible: root.menu
        anchors.horizontalCenter: parent.horizontalCenter
        y: root.centerY - height * 0.5
        width: Math.max(360 * root.unit, playText.implicitWidth + 40)
        height: 108 * root.unit
        radius: 20 * root.unit
        color: "#161b22"
        border.color: Qt.alpha(root.colAccent, 0.55)
        border.width: 1
        GameText {
            id: playText
            anchors.centerIn: parent
            text: root.tr("PLAY")
            color: root.colText
            size: 44
        }
    }
    FieldText {
        visible: root.menu
        offset: 344
        text: root.tr("Click, or press T or Space, to play")
        color: root.colText
        size: 26
    }

    // ---- End of a run ----
    FieldText {
        visible: root.gameOver
        offset: 310
        text: root.missText
        color: root.colMiss
        size: 34
    }
    FieldText {
        visible: root.gameOver
        offset: 354
        text: root.tr("+%1 ◇ this run").arg(root.runOrbs)
        color: root.colGold
    }
    FieldText {
        visible: root.gameOver
        offset: 398
        text: root.tr("Click, or press T or Space, to play")
        color: root.colText
        size: 26
    }

    GameText {
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.bottom
        anchors.bottomMargin: 10
        visible: !root.playing
        text: root.tr("Full game on Android") + " · pulse.talesam.org"
        color: root.colDim
        size: 22
    }
}
