{
  lib,
  python3Packages,
}:
python3Packages.buildPythonApplication {
  pname = "vyborka";
  version = "0.1.0";
  pyproject = true;

  src = lib.cleanSourceWith {
    src = ../.;
    filter = path: type: let
      base = baseNameOf path;
    in
      !(lib.hasInfix ".sqlite3" base || base == "result" || base == "__pycache__");
  };

  build-system = [python3Packages.setuptools];

  # tests use the standard library only and need no network
  checkPhase = ''
    runHook preCheck
    python -m unittest discover -s tests -t .
    runHook postCheck
  '';

  pythonImportsCheck = ["vyborka"];

  meta = {
    description = "\"Would you rather\" Telegram bot with a web panel";
    mainProgram = "vyborka";
  };
}
