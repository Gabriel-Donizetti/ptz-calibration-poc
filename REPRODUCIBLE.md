# Execução reproduzível

O [README](README.md) reúne instalação, provisionamento, cadastro local,
captura e execução dos modelos. O exemplo versionado não contém fotografias e
não comprova resultados de inferência.

`north_experiment.py run` registra configuração efetiva, hashes de fontes,
pesos, mapas, imagens e versões. Salva todas as hipóteses e distribuições antes
de carregar uma referência independente opcional. `compare` verifica a
igualdade das previsões sem incluir timestamps.

Os perfis e sigmas são declarados no JSON antes da execução. O backend não
recebe o Pan como prior de orientação. A conversão para Pan do norte ocorre
depois da previsão. TF32 fica desativado, a seed é explícita e operações sem
suporte determinístico falham. Isso não garante igualdade entre plataformas
nem precisão geográfica.

O bloqueio de conexões de sockets Python durante a inferência evita downloads
implícitos nesse fluxo; não é uma barreira de segurança do sistema operacional.
O provisionamento explícito em `prepare_assets.py` pode usar rede. As imagens
não são enviadas a um serviço de inferência remoto pelo código do backend.

`capture-opposite` captura a posição atual e outra a 180°, preserva Tilt/Zoom e
verifica restauração. Não modifica presets, rondas ou Initial Position. O
operador precisa pausar o controlador externo. Em disputa de controle, confira
o registro de recuperação e não trate o resultado como calibração aceita.

Use `--reference arquivo.json` em `run` para comparar hipóteses com azimutes
medidos independentemente. Exemplo fictício de formato:

```json
{
  "schema_version": 1,
  "source": "Descreva instrumento, método e incerteza da medição",
  "headings": {"local:0": 123.0}
}
```

As chaves devem corresponder aos IDs dos frames do relatório. A referência é
lida somente depois de gravar e calcular o hash das previsões. O software não
atesta sua independência nem a qualidade da medição.
