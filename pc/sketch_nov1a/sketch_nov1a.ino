#include <ESP32Servo.h>

constexpr int OPEN_ANGLE = 180;
constexpr unsigned long SERVO_SETTLE_MS = 700;
constexpr unsigned long CAMERA_SETTLE_MS = 350;

struct Arm {
  Servo rotate;
  Servo grip;
  int rotatePin;
  int gripPin;
  int ccw;
  int center;
  int cw;
  int close;
  bool closed;
  bool centered;
};

Arm leftArm = {Servo(), Servo(), 22, 18, 14, 77, 142, 127, false, false};
Arm rightArm = {Servo(), Servo(), 15, 17, 14, 79, 144, 128, false, false};

void attachArm(Arm& arm);
void setGrip(Arm& arm, bool close);
void setRotation(Arm& arm, int angle);
void turnLayer(Arm& active, bool clockwise, int turns);
void rotateCube(Arm& active, Arm& other, bool clockwise);
void recenterClaw(Arm& active, Arm& other);

struct ScanStep {
  char arm;
  bool clockwise;
  char face;
};

const ScanStep scanSteps[] = {
  {'R', false, 'U'},
  {'R', true,  '-'},
  {'L', true,  '-'},
  {'R', true,  '-'},
  {'L', false, 'L'},
  {'L', true,  'B'},
  {'L', true,  'R'},
  {'L', true,  'F'},
  {'L', true,  '-'},
  {'R', true,  '-'},
  {'L', false, 'D'}
};

constexpr int SCAN_STEP_COUNT = sizeof(scanSteps) / sizeof(scanSteps[0]);
int scanIndex = 0;
bool scanning = false;
bool stopRequested = false;
bool centeringAfterStop = false;
String input;
bool lineTooLong = false;

String readLine() {
  while (Serial.available() > 0) {
    const char character = static_cast<char>(Serial.read());
    if (character == '\n') {
      input.trim();
      const String command = lineTooLong ? String() : input;
      if (lineTooLong) {
        Serial.println("ERR COMMAND Line too long");
      }
      input = "";
      lineTooLong = false;
      return command;
    }

    if (character != '\r') {
      if (input.length() < 40) {
        input += character;
      } else {
        lineTooLong = true;
      }
    }
  }
  return String();
}

void waitForSettling(unsigned long duration, bool interruptible) {
  const unsigned long start = millis();
  for (;;) {
    if (readLine() == "STOP" && !centeringAfterStop) {
      stopRequested = true;
    }
    if (millis() - start >= duration || (interruptible && stopRequested)) {
      return;
    }
    delay(1);
  }
}

void attachArm(Arm& arm) {
  arm.rotate.attach(arm.rotatePin);
  arm.grip.attach(arm.gripPin);
}

void setGrip(Arm& arm, bool close) {
  if (stopRequested || arm.closed == close) {
    return;
  }
  arm.grip.write(close ? arm.close : OPEN_ANGLE);
  arm.closed = close;
  waitForSettling(SERVO_SETTLE_MS, false);
}

void setRotation(Arm& arm, int angle) {
  if (stopRequested) {
    return;
  }
  arm.rotate.write(angle);
  arm.centered = angle == arm.center;
  // Перед перехватом привод должен дойти до заданного положения.
  waitForSettling(SERVO_SETTLE_MS, false);
}

void centerArms() {
  if (stopRequested) {
    return;
  }
  leftArm.rotate.write(leftArm.center);
  rightArm.rotate.write(rightArm.center);
  leftArm.centered = true;
  rightArm.centered = true;
  waitForSettling(SERVO_SETTLE_MS, false);
}

bool bothClawsClosed() {
  return leftArm.closed && rightArm.closed;
}

void turnLayer(Arm& active, bool clockwise, int turns) {
  for (int i = 0; i < turns && !stopRequested; ++i) {
    setRotation(active, clockwise ? active.cw : active.ccw);
    setGrip(active, false);
    setRotation(active, active.center);
    setGrip(active, true);
  }
}

void rotateCube(Arm& active, Arm& other, bool clockwise) {
  // При перевороте всего кубика вторая клешня освобождает его в обе стороны.
  setGrip(other, false);
  setRotation(active, clockwise ? active.cw : active.ccw);
  setGrip(other, true);
  setGrip(active, false);
  setRotation(active, active.center);
  setGrip(active, true);
}

void rotateByArm(char arm, bool clockwise) {
  if (arm == 'L') {
    rotateCube(leftArm, rightArm, clockwise);
  } else {
    rotateCube(rightArm, leftArm, clockwise);
  }
}

void turnFace(char face, bool clockwise, int turns) {
  switch (face) {
    case 'L':
      turnLayer(leftArm, clockwise, turns);
      break;
    case 'D':
      turnLayer(rightArm, clockwise, turns);
      break;
    case 'F':
      rotateByArm('L', true);
      turnLayer(rightArm, clockwise, turns);
      rotateByArm('L', false);
      break;
    case 'B':
      rotateByArm('R', true);
      turnLayer(leftArm, clockwise, turns);
      rotateByArm('R', false);
      break;
    case 'U':
      rotateByArm('L', true);
      rotateByArm('L', true);
      turnLayer(rightArm, clockwise, turns);
      rotateByArm('L', false);
      rotateByArm('L', false);
      break;
    case 'R':
      rotateByArm('R', true);
      rotateByArm('R', true);
      turnLayer(leftArm, clockwise, turns);
      rotateByArm('R', false);
      rotateByArm('R', false);
      break;
  }
}

bool validMove(const String& move) {
  if (move.length() < 1 || move.length() > 2) {
    return false;
  }
  if (String("URFDLB").indexOf(move[0]) < 0) {
    return false;
  }
  return move.length() == 1 || move[1] == '\'' || move[1] == '2';
}

void executeMove(const String& move) {
  if (!validMove(move)) {
    Serial.println("ERR MOVE Invalid move");
    return;
  }

  const bool clockwise = move.length() == 1 || move[1] != '\'';
  const int turns = move.length() == 2 && move[1] == '2' ? 2 : 1;
  turnFace(move[0], clockwise, turns);

  if (!stopRequested) {
    Serial.println("OK MOVE");
  }
}

void advanceScan() {
  if (scanIndex >= SCAN_STEP_COUNT) {
    Serial.println("ERR SCAN_NEXT No steps left");
    return;
  }

  const ScanStep& step = scanSteps[scanIndex++];
  rotateByArm(step.arm, step.clockwise);
  if (stopRequested) {
    return;
  }

  if (step.face != '-') {
    waitForSettling(CAMERA_SETTLE_MS, true);
    if (stopRequested) {
      return;
    }
  }

  if (scanIndex == SCAN_STEP_COUNT) {
    scanning = false;
    scanIndex = 0;
  }

  Serial.print("OK SCAN_NEXT ");
  Serial.println(step.face);
}

void recenterClaw(Arm& active, Arm& other) {
  if (!active.centered) {
    setGrip(other, true);
    setGrip(active, false);
    setRotation(active, active.center);
    setGrip(active, true);
  }
}

void stopAtCenter() {
  scanning = false;
  scanIndex = 0;
  stopRequested = false;
  centeringAfterStop = true;
  recenterClaw(leftArm, rightArm);
  recenterClaw(rightArm, leftArm);
  setGrip(leftArm, true);
  setGrip(rightArm, true);
  centeringAfterStop = false;
  Serial.println("OK STOP");
}

void handleCommand(const String& command) {
  if (command == "PING") {
    Serial.println("OK PING");
  } else if (command == "STOP") {
    stopRequested = true;
  } else if (command == "SCAN_NEXT" && scanning) {
    advanceScan();
  } else if (scanning) {
    Serial.println("ERR STATE Scan in progress");
  } else if (command == "OPEN") {
    setGrip(leftArm, false);
    setGrip(rightArm, false);
    centerArms();
    if (!stopRequested) {
      Serial.println("OK OPEN");
    }
  } else if (command == "CLOSE") {
    setGrip(leftArm, true);
    setGrip(rightArm, true);
    if (!stopRequested) {
      Serial.println("OK CLOSE");
    }
  } else if (!bothClawsClosed()) {
    Serial.println("ERR GRIP Close both claws first");
  } else if (command.startsWith("MOVE ")) {
    executeMove(command.substring(5));
  } else if (command == "SCAN_START") {
    scanIndex = 0;
    scanning = true;
    Serial.println("OK SCAN_START");
  } else {
    Serial.println("ERR COMMAND Unknown command");
  }
}

void setup() {
  Serial.begin(115200);

  attachArm(leftArm);
  attachArm(rightArm);
  leftArm.grip.write(OPEN_ANGLE);
  rightArm.grip.write(OPEN_ANGLE);
  delay(SERVO_SETTLE_MS);
  centerArms();

  Serial.println("READY");
}

void loop() {
  const String command = readLine();
  if (command.length() > 0) {
    handleCommand(command);
    if (stopRequested) {
      stopAtCenter();
    }
  }
  delay(1);
}
