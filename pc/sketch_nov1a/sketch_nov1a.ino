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

Arm leftArm = {Servo(), Servo(), 22, 18, 13, 77, 142, 126, false, false};
Arm rightArm = {Servo(), Servo(), 15, 17, 14, 79, 144, 128, false, false};

void attachArm(Arm& arm);
void setGrip(Arm& arm, bool close);
bool setRotation(Arm& arm, int angle);
bool turnLayer(Arm& active, bool clockwise);
bool rotateCube(Arm& active, Arm& other, bool clockwise);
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
bool abortRequested = false;
bool shutdownRequested = false;

struct MotionStep {
  char arm;
  bool clockwise;
  bool wholeCube;
};

MotionStep motion[6];  // До двух установочных, двух рабочих и двух обратных поворотов.
int motionCount = 0;
int motionIndex = 0;
const char* motionReply = nullptr;
char scanFace = '\0';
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
    const String command = readLine();
    if (command == "SHUTDOWN") {
      shutdownRequested = true;
    } else if (command == "ABORT") {
      abortRequested = true;
    }
    if (!centeringAfterStop && (command == "STOP" || abortRequested || shutdownRequested)) {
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

bool setRotation(Arm& arm, int angle) {
  if (stopRequested) {
    return false;
  }
  arm.rotate.write(angle);
  arm.centered = angle == arm.center;
  // Перед перехватом привод должен дойти до заданного положения.
  waitForSettling(SERVO_SETTLE_MS, false);
  return true;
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

bool turnLayer(Arm& active, bool clockwise) {
  const bool turned = setRotation(active, clockwise ? active.cw : active.ccw);
  setGrip(active, false);
  setRotation(active, active.center);
  setGrip(active, true);
  return turned;
}

bool rotateCube(Arm& active, Arm& other, bool clockwise) {
  setGrip(other, false);
  const bool turned = setRotation(active, clockwise ? active.cw : active.ccw);
  setGrip(other, true);
  setGrip(active, false);
  setRotation(active, active.center);
  setGrip(active, true);
  return turned;
}

void addMotion(char arm, bool clockwise, bool wholeCube, int count) {
  for (int i = 0; i < count; ++i) {
    motion[motionCount++] = {arm, clockwise, wholeCube};
  }
}

void runMotion() {
  while (motionIndex < motionCount && !stopRequested) {
    const MotionStep& step = motion[motionIndex];
    Arm& active = step.arm == 'L' ? leftArm : rightArm;
    Arm& other = step.arm == 'L' ? rightArm : leftArm;
    const bool turned = step.wholeCube ? rotateCube(active, other, step.clockwise)
                                       : turnLayer(active, step.clockwise);
    if (turned) {
      ++motionIndex;
    }
  }

  if (stopRequested) {
    return;
  }
  if (scanFace != '\0' && scanFace != '-') {
    waitForSettling(CAMERA_SETTLE_MS, true);
    if (stopRequested) {
      return;
    }
  }

  Serial.print("OK ");
  if (scanFace == '\0') {
    Serial.println(motionReply);
  } else {
    ++scanIndex;
    if (scanIndex == SCAN_STEP_COUNT) {
      scanning = false;
      scanIndex = 0;
    }
    Serial.print("SCAN_NEXT ");
    Serial.println(scanFace);
  }
  motionReply = nullptr;
}

void beginMotion(const char* reply, char face) {
  motionReply = reply;
  motionCount = 0;
  motionIndex = 0;
  scanFace = face;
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

void executeMove(const String& move, bool restoreOrientation) {
  if (!validMove(move)) {
    Serial.println("ERR MOVE Invalid move");
    return;
  }

  const bool clockwise = move.length() == 1 || move[1] != '\'';
  const int turns = move.length() == 2 && move[1] == '2' ? 2 : 1;
  const char face = move[0];
  const char layerArm = face == 'L' || face == 'B' || face == 'R' ? 'L' : 'R';
  const char orientationArm = layerArm == 'L' ? 'R' : 'L';
  const int setupTurns = face == 'U' || face == 'R' ? 2 : (face == 'F' || face == 'B');

  beginMotion(restoreOrientation ? "MOVE" : "MOVE_LAST", '\0');
  addMotion(orientationArm, true, true, setupTurns);
  addMotion(layerArm, clockwise, false, turns);
  if (restoreOrientation) {
    addMotion(orientationArm, false, true, setupTurns);
  }
  runMotion();
}

void advanceScan() {
  const ScanStep& step = scanSteps[scanIndex];
  beginMotion("SCAN_NEXT", step.face);
  addMotion(step.arm, step.clockwise, true, 1);
  runMotion();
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
  stopRequested = false;
  centeringAfterStop = true;
  recenterClaw(leftArm, rightArm);
  recenterClaw(rightArm, leftArm);

  if (shutdownRequested) {
    setGrip(leftArm, false);
    setGrip(rightArm, false);
  } else {
    setGrip(leftArm, true);
    setGrip(rightArm, true);
    if (shutdownRequested) {
      setGrip(leftArm, false);
      setGrip(rightArm, false);
    }
  }

  if (abortRequested || shutdownRequested) {
    scanning = false;
    scanIndex = 0;
    motionReply = nullptr;
  }
  centeringAfterStop = false;
  Serial.println(shutdownRequested ? "OK SHUTDOWN" : abortRequested ? "OK ABORT" : "OK STOP");
  abortRequested = false;
  shutdownRequested = false;
}

void handleCommand(const String& command) {
  if (command == "PING") {
    Serial.println("OK PING");
  } else if (command == "STOP" || command == "ABORT" || command == "SHUTDOWN") {
    stopRequested = true;
    abortRequested = command == "ABORT";
    shutdownRequested = command == "SHUTDOWN";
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
    if (!abortRequested && !shutdownRequested) {
      Serial.println("OK CLOSE");
    }
  } else if (!bothClawsClosed()) {
    Serial.println("ERR GRIP Close both claws first");
  } else if (command == "RESUME" && motionReply) {
    runMotion();
  } else if (motionReply) {
    Serial.println("ERR STATE Use RESUME or ABORT");
  } else if (command == "SCAN_NEXT" && scanning) {
    advanceScan();
  } else if (scanning) {
    Serial.println("ERR STATE Scan in progress");
  } else if (command.startsWith("MOVE ")) {
    executeMove(command.substring(5), true);
  } else if (command.startsWith("MOVE_LAST ")) {
    executeMove(command.substring(10), false);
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
