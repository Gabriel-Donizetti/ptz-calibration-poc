# Como funciona o OrienterNet na POC de norte geográfico

A principal biblioteca utilizada é o **OrienterNet**, um modelo de visão
computacional da Meta Reality Labs. Ele estima onde uma foto foi tirada e para
qual direção a câmera estava olhando, comparando a imagem com um mapa do
OpenStreetMap. [Documentação oficial do OrienterNet](https://github.com/facebookresearch/OrienterNet).

Nesta POC, fornecemos a latitude e longitude cadastradas da câmera. Isso
concentra a busca no entorno da instalação. O azimute é o ângulo geográfico da
direção observada: norte corresponde a 0°, leste a 90°, sul a 180° e oeste a 270°.

## Como o OrienterNet estima a direção

1. **Analisa a imagem.** A rede extrai padrões visuais que ajudam a relacionar a
   cena com a estrutura do ambiente.
2. **Cria uma representação vista de cima.** Essa representação interna,
   aprendida pela rede, permite comparar a perspectiva da câmera com um mapa.
3. **Analisa o mapa.** O OpenStreetMap fornece estruturas como ruas e contornos
   de construções.
4. **Testa posições e rotações.** A rede procura o alinhamento entre as duas
   representações que recebe a maior pontuação.

Esse processo de comparação entre imagem e mapa é descrito no
[repositório oficial do OrienterNet](https://github.com/facebookresearch/OrienterNet).

**O norte vem da orientação geográfica do mapa.** Ao encontrar um alinhamento,
o modelo consegue propor o azimute da imagem. Uma hipótese de 80°, por exemplo,
significa que a câmera parece estar olhando para uma direção próxima do leste.

## Para que usamos o PerspectiveFields

O **PerspectiveFields** auxilia na interpretação da geometria da imagem. Ele
estima parâmetros como:

- **Roll:** rotação que deixa a imagem inclinada para um dos lados.
- **Pitch:** inclinação da câmera para cima ou para baixo.
- **Campo de visão:** abertura angular da imagem.

Essas estimativas ajudam a interpretar a perspectiva e o tamanho aparente dos
objetos. Elas também podem apresentar erro.
[Documentação oficial do PerspectiveFields](https://github.com/jinlinyi/PerspectiveFields).

Na POC, comparamos um perfil com campo de visão estimado pela rede e outro com
campo de visão fixo declarado no JSON. O perfil fixo só é aplicado no Zoom
nativo para o qual foi declarado. Esses parâmetros ópticos ainda precisam ser
validados na instalação.

## O que o nosso script acrescenta

O script executa os modelos localmente e:

- Usa os perfis ópticos e as incertezas de posição declarados no JSON.
- Guarda a distribuição de pontuações dos ângulos e todas as hipóteses avaliadas.
- Converte o azimute estimado para o Pan que corresponderia ao norte.
- Compara as hipóteses e verifica se existe consistência suficiente.

O Pan informado pela API é usado depois da inferência para fazer essa conversão.
Ele não é fornecido ao OrienterNet como uma indicação da direção geográfica.
O status `INCONCLUSIVE` é uma decisão das regras de validação do nosso script.

## Como calculamos o Pan do norte

Supondo que o Pan aumente no sentido horário, visto de cima:

```text
Pan do norte = (Pan observado − azimute estimado) % 360
```

O operador `% 360` mantém o resultado no intervalo de 0° a menos de 360°.

Exemplo fictício:

| Pan informado pela câmera | Azimute estimado pela rede | Pan calculado para o norte |
|---:|---:|---:|
| 120° | 80° | 40° |
| 300° | 260° | 40° |

As duas imagens concordam que o norte estaria no Pan 40°. O Pan nativo da
câmera continua com sua origem original; o resultado representa uma referência
lógica para converter Pan em azimute geográfico.

O código também aceita Pan crescente no sentido contrário. A fórmula geral é:

```text
Pan do norte = (Pan observado − sinal_pan × azimute estimado) % 360

sinal_pan = +1 para sentido horário
sinal_pan = −1 para sentido anti-horário
```

O sentido e a unidade do Pan precisam corresponder ao equipamento real.

## O que verificamos com duas direções opostas

O modo `capture-opposite` captura a direção atual e outra a 180° dela,
preservando Tilt e Zoom. Depois verifica o retorno à posição inicial. A ronda
externa precisa estar pausada para evitar disputa de controle.

Na análise, esperamos que:

- Os azimutes estimados para as imagens difiram aproximadamente 180°.
- As duas imagens produzam aproximadamente o mesmo Pan para o norte.

Os 180° comandados não são fornecidos à rede para forçar sua previsão. Essa
informação é usada depois para comparar os resultados.

## Limitações e interpretação do resultado

O modelo pode propor um alinhamento errado ou vários alinhamentos parecidos.
Por isso, o script avalia a sensibilidade aos parâmetros, a distribuição das
hipóteses e a concordância entre imagens. Os limiares adotados são heurísticos;
a pontuação do modelo não equivale a uma probabilidade de acerto medida em campo.

O teste de duas direções verifica a consistência das previsões. Um erro de
orientação comum às duas imagens pode passar nessa verificação. Para confirmar
o norte geográfico, precisamos comparar o resultado com uma referência
geográfica independente.

As instruções para executar a POC estão no arquivo
[REPRODUCIBLE.md](REPRODUCIBLE.md).
