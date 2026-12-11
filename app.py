"""Menu em português para executar a POC sem montar comandos e caminhos."""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
import getpass
import os
from pathlib import Path
import sys
import traceback
import uuid
from zoneinfo import ZoneInfo

from isapi import ISAPI
from north_analysis import load_config
from north_capture import capture_opposite
from north_experiment import ReadOnlyCamera, run_experiment

ROOT = Path(__file__).resolve().parent
REASONS = {
    "NO_USABLE_PREDICTIONS": "Não há previsões utilizáveis.",
    "INSUFFICIENT_VIEW_DIVERSITY": "Faltam imagens em direções diferentes.",
    "PARAMETER_SENSITIVITY": "As estimativas mudam muito entre os parâmetros testados.",
    "AMBIGUOUS_MODEL_POSTERIOR": "Algumas previsões têm distribuição angular ambígua.",
    "NORTH_HYPOTHESES_DISAGREE": "Os candidatos ao norte discordam entre si.",
    "UNDEFINED_CIRCULAR_CONSENSUS": "Não há uma direção média definida.",
    "OPPOSITE_VIEW_INCONSISTENCY": "As duas vistas não reproduzem a rotação comandada.",
}


def choose(prompt, allowed, default=None):
    while True:
        value = input(prompt).strip() or default
        if value in allowed:
            return value
        print("Opção inválida. Digite um dos números mostrados.")


def choose_camera():
    paths = sorted((ROOT / "experiments").glob("*.json"))
    local_paths = [path for path in paths if path.name != "example.json"]
    paths = local_paths or paths
    if not paths:
        raise ValueError("Crie experiments/local-camera.json a partir de experiments/example.json")
    print("\nQual câmera?")
    cameras = [(path, load_config(path)) for path in paths]
    for index, (path, config) in enumerate(cameras, 1):
        name = config["camera"]["id"]
        print(f"{index}. {name}")
    value = choose("Câmera [1]: ", {str(index) for index in range(1, len(cameras) + 1)}, "1")
    path, config = cameras[int(value) - 1]
    return path, config, config["camera"]["id"]


def new_session(camera_id):
    stamp = datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%Y%m%d-%H%M%S")
    folder = ROOT / "runs" / f"{camera_id}-{stamp}-{uuid.uuid4().hex[:8]}"
    folder.mkdir(parents=True, exist_ok=False)
    return folder


def logged(log_path, operation):
    with Path(log_path).open("a", encoding="utf-8") as stream:
        try:
            with redirect_stdout(stream), redirect_stderr(stream):
                return operation()
        except BaseException:
            traceback.print_exc(file=stream)
            raise


def analyze(config_path, session):
    print("\nAnalisando imagens com os modelos locais. Aguarde...")
    report = logged(session / "execution.log", lambda: run_experiment(config_path, session / "analysis"))
    result = report["evaluation"]
    if result["status"] == "INCONCLUSIVE":
        print("\nResultado: INCONCLUSIVO — as imagens ainda não sustentam uma calibração.")
    else:
        print("\nResultado: CONSISTENTE ENTRE IMAGENS — o norte real ainda precisa ser validado.")
    for reason in result["reasons"]:
        print("- " + REASONS.get(reason, reason))
    if result["candidate_north_pan_degrees"] is not None:
        print(f"Pan candidato ao norte: {result['candidate_north_pan_degrees']:.2f}°")
    print(f"\nRelatório: {session / 'analysis/report.md'}")
    print(f"Detalhes da execução: {session / 'execution.log'}")
    print("Nenhuma calibração de norte foi gravada na câmera.")
    return report


def show_api_check():
    path = ROOT / "docs/initial-position.md"
    print("\nReferência de API: PUT /ISAPI/PTZCtrl/channels/1/homePosition")
    print("O suporte e o efeito sobre Pan 0° devem ser verificados no firmware de cada equipamento.")
    print("Esta opção mostra documentação e não altera a câmera.")
    print(f"Documentação: {path}")


def main():
    print("\nPOC — norte geográfico da câmera\n")
    print("1. Analisar imagens já salvas (sem acessar a câmera)")
    print("2. Capturar duas vistas opostas e analisar (movimenta a câmera)")
    print("3. Ler sobre a API Initial Position (sem acessar a câmera)")
    print("0. Sair")
    option = choose("\nOpção [1]: ", {"0", "1", "2", "3"}, "1")
    if option == "0":
        return 0
    if option == "3":
        show_api_check()
        return 0
    config_path, config, name = choose_camera()
    identity = config["camera"]
    if option == "2":
        print(f"\nCâmera: {name} — {identity.get('url', 'endereço não configurado')}")
        print("O teste captura a posição atual, gira Pan em 180° e verifica o retorno à posição inicial.")
        print("Pause a ronda no Axxon/outro controlador e mantenha o controle PTZ livre durante a captura.")
        if input("A ronda está pausada e o controle está livre? [s/N]: ").strip().lower() != "s":
            print("Captura cancelada. Nenhuma conexão ou movimento enviado.")
            return 0
        if "url" not in identity or "user" not in identity:
            raise ValueError("Cadastre camera.url e camera.user no JSON da câmera")
        password = os.environ.get("PTZ_PASSWORD") or getpass.getpass("Senha da câmera: ")
        api = ISAPI(identity["url"], identity["user"], password, angle_unit=identity["angle_unit"])
        session = new_session(identity["id"])
        print("\nCapturando as duas direções e verificando restauração...")
        print(f"Registro da operação: {session / 'capture/capture-operation.json'}")
        operation = logged(session / "execution.log", lambda: capture_opposite(
            api, ReadOnlyCamera(api).snapshot, config, session / "capture", exclusive_ptz=True))
        if not operation["complete"] or not operation["restored"]:
            raise RuntimeError("Captura/restauração incompleta; consulte capture-operation.json antes de repetir")
        print("Posição inicial restaurada. Você já pode retomar a ronda.")
        config_path = session / "capture/experiment.json"
    else:
        print(f"\nUsando imagens já salvas de {name}. A câmera não será acessada.")
        session = new_session(identity["id"])
    print(f"Pasta desta execução: {session}")
    analyze(config_path, session)
    return 0


def entrypoint():
    try:
        return main()
    except EOFError:
        print("\nEntrada encerrada.")
        return 0
    except KeyboardInterrupt:
        print("\nOperação interrompida. Se houve movimento, confira capture-operation.json para verificar a restauração.")
        return 130
    except Exception as error:
        print(f"\nFalha ({type(error).__name__}): {error}", file=sys.stderr)
        print("Consulte execution.log e capture-operation.json, quando existir, na pasta da execução.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(entrypoint())
