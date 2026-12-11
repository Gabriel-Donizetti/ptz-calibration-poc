# POC de norte geográfico para câmeras PTZ

Estima o azimute de imagens com OrienterNet, PerspectiveFields e um mapa OSM
local. Usa o Pan observado para calcular um candidato ao norte e compara todas
as hipóteses. Uma saída consistente ainda exige validação geográfica
independente. O programa não aplica automaticamente uma calibração.

Este repositório foi preparado a partir de uma POC local. Capturas, mapas reais,
cadastros de instalações, resultados e credenciais operacionais não fazem parte
da publicação. O diretório original de trabalho foi preservado separadamente.

## Primeiro: executar os testes sem câmera e sem modelos

Requer Python 3.12 e suporte a `venv`:

```bash
git clone https://github.com/Gabriel-Donizetti/ptz-calibration-poc.git
cd ptz-calibration-poc
python3.12 -m venv .venv
.venv/bin/python -m unittest discover -s tests -v
./iniciar.sh
```

O menu apresenta análise de capturas locais, captura de duas vistas opostas e
documentação de Initial Position. A opção 3 lê documentação sem acessar câmera.

**O exemplo é somente um template sintético.** O mapa tem geometria inventada,
as coordenadas são fictícias e o manifest não contém imagens. Uma tentativa de
inferência nesse template informa que faltam capturas; não representa um teste
real do OrienterNet. Os testes automatizados usam dados artificiais, um backend
simulado e uma câmera HTTP em localhost.

## Preparar a inferência local

Instale as dependências no ambiente criado acima:

```bash
.venv/bin/python -m pip install torch==2.5.1+cu121 torchvision==0.20.1+cu121 \
  --index-url https://download.pytorch.org/whl/cu121
.venv/bin/python -m pip install -r vision-test/requirements-lock.txt
.venv/bin/python -m pip check
```

O lock registra o ambiente da POC, com PyTorch 2.5.1/CUDA 12.1. A inferência foi
executada na POC original com uma GPU NVIDIA; um ambiente novo precisa de
hardware/driver compatíveis. O template declara `device: cuda`. Declare `cpu`
explicitamente para tentar execução em CPU; não há fallback automático.

Provisione fontes e pesos oficiais, após ler as licenças em
[THIRD_PARTY.md](THIRD_PARTY.md). O download dos pesos tem aproximadamente 1,4 GB:

```bash
python3 prepare_assets.py --download
```

Se já tiver os assets da POC local, reutilize-os sem baixar novamente:

```bash
python3 prepare_assets.py --from-dir /caminho/local/vision-test
```

Esse comando cria links locais ignorados pelo Git, verifica os commits e os
hashes dos pesos e prepara o cache do PerspectiveFields. Os assets não são
redistribuídos neste repositório. A inferência roda offline e falha se faltarem
arquivos; somente o provisionamento explícito usa rede.

## Cadastrar uma instalação

```bash
cp experiments/example.json experiments/local-camera.json
mkdir -p data/local-camera
printf '[]\n' > data/local-camera/manifest.json
```

Edite `experiments/local-camera.json` com:

- Endereço HTTP(S), usuário e identificação da câmera. Não grave a senha.
- Latitude e longitude reais da instalação.
- Unidade e sentido de crescimento do Pan, verificados no equipamento.
- Um arquivo OSM do entorno, abrangendo todo o raio configurado.
- Manifest das imagens e sua origem, com caminhos relativos ao JSON ou absolutos.
- Perfis ópticos correspondentes ao equipamento e ao Zoom efetivamente usado.

Por exemplo, ajuste `map_file` para `../data/local-camera/local.osm` e
`inputs[0].manifest` para `../data/local-camera/manifest.json`. Prepare o OSM
separadamente a partir do OpenStreetMap; a POC ainda não baixa o mapa nem busca
coordenadas no seu banco automaticamente.

Arquivos em `data/`, cadastros locais em `experiments/` e resultados em `runs/`
são ignorados pelo Git. O menu lista os cadastros locais e deixa de oferecer o
template quando encontra uma configuração própria.

## Coletar sem movimentar

```bash
.venv/bin/python north_experiment.py collect \
  --config experiments/local-camera.json --output runs/coleta-01
```

Usa somente GET de status e JPEG. Aceita as primeiras capturas estáveis em
direções distintas no Zoom mínimo declarado e registra rejeições. Pode terminar
incompleto se a ronda não fornecer imagens adequadas. A senha é solicitada sem
eco ou pode vir de `PTZ_PASSWORD` no ambiente; não passe a senha como argumento.

## Capturar duas direções opostas e analisar

**Pause a ronda externa e mantenha o PTZ livre antes de usar esse modo.**

Execute `./iniciar.sh`, escolha a opção 2 e selecione seu cadastro. O programa
captura a direção atual, gira Pan em 180°, preserva Tilt e Zoom e verifica o
retorno à posição original. Só inicia a inferência após restauração confirmada.
Se outro controlador disputar o PTZ, interrompe o fluxo; confira
`capture/capture-operation.json` para recuperação.

O menu não pausa o Axxon automaticamente. O helper experimental
`vision-test/capture_axxon.py` usa sessões PTZ, mas não está integrado ao menu e
depende da configuração/permissão da telemetria no VMS. O lock direto da câmera
não garante exclusividade contra controladores externos.

## Analisar capturas existentes

O manifest segue este formato, com valores ilustrativos:

```json
[
  {
    "file": "direction-a.jpg",
    "native_position": {"azimuth": 1200, "elevation": 30, "absoluteZoom": 10},
    "matching_position_before_and_after_capture": true
  }
]
```

O campo de estabilidade só deve ser verdadeiro quando houve leituras iguais de
Pan/Tilt/Zoom antes e depois da captura. Isso é um filtro de telemetria e não
prova sincronismo exato do JPEG. Uma imagem isolada não satisfaz a diversidade
mínima exigida pela política de avaliação.

```bash
.venv/bin/python north_experiment.py run \
  --config experiments/local-camera.json --output runs/analise-01
```

Use uma pasta de saída nova. Os arquivos principais são `report.md`,
`report.json`, `raw-predictions.json` e `effective-config.json`. O menu cria essas
pastas automaticamente e mostra motivos de resultados inconclusivos em português.

## Repetibilidade e limites

```bash
.venv/bin/python north_experiment.py run \
  --config experiments/local-camera.json --output runs/analise-02
.venv/bin/python north_experiment.py compare runs/analise-01 runs/analise-02
```

O código registra hashes, parâmetros, versões e distribuições de todas as
hipóteses. Repete com seed explícita e algoritmos determinísticos, sem selecionar
manualmente o melhor perfil. Igualdade numérica no mesmo ambiente não comprova
precisão geográfica nem garante igualdade entre plataformas diferentes.

- `INCONCLUSIVE`: faltam dados ou há ambiguidade/divergência entre hipóteses.
- `CONSISTENT_BUT_UNVALIDATED`: passou na consistência interna; exige referência
  independente para confirmar o norte real.
- `FAILED`: erro registrado; a execução não foi descartada para favorecer o resultado.

O template usa uma hipótese VFOV 34,4° no Zoom nativo 10, ainda sem calibração
física da sua instalação. Ajuste-a com evidência do equipamento; não a escolha
com base no resultado que deseja obter. A conversão de Pan depende de unidade e
sentido corretos. As estimativas da POC original ficaram inconclusivas e não
constituem uma calibração aceita.

## Documentação

- [Funcionamento dos modelos e cálculo do norte](como-funciona-orienternet.md).
- [API Initial Position e limites de verificação](docs/initial-position.md).
- [Calibração assistida com uma referência conhecida](calibracao-assistida.md).
- [Licenças e origem dos componentes de pesquisa](THIRD_PARTY.md).
