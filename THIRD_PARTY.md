# Componentes externos

Os modelos, pesos e mapas não estão incluídos neste repositório. O uso de cada
componente continua sujeito à licença do respectivo titular.

| Componente | Origem e versão da POC | Restrição relevante |
|---|---|---|
| OrienterNet | [Meta Reality Labs](https://github.com/facebookresearch/OrienterNet), commit `0280b6e248046dc7d714801d7d0651a162fd5a63` | Implementação e pesos seguem CC-BY-NC, conforme a licença do projeto. |
| PerspectiveFields | [University of Michigan / Adobe Research](https://github.com/jinlinyi/PerspectiveFields), commit `d54be737d6eacfb9d39a2b7079a494924b45bb6c` | Adobe Research License: finalidade não comercial e restrição de redistribuição dos materiais. Consulte a licença original. |
| Mapas OpenStreetMap reais | [OpenStreetMap](https://www.openstreetmap.org/copyright) | ODbL e atribuição aplicáveis ao mapa fornecido pelo operador. |

A integração é uma prova de conceito de pesquisa. Sua publicação não concede
permissão para implantação comercial dos modelos. Os arquivos são obtidos das
fontes oficiais pelo próprio operador; os materiais de pesquisa não são
redistribuídos aqui. O arquivo `examples/synthetic-map.osm` é uma fixture
inventada para demonstrar o formato, sem dados extraídos de uma instalação real.

Hashes dos pesos usados na POC, também verificados pelo backend:

```text
orienternet_mgl.ckpt
47b65161e4ea0a6e4d8f1865dec677dd09756d51fde1435265346d0779d23d23

paramnet_360cities_edina_rpf.pth
58fe0285fe5d4592aec77e9ef57ac94273deb79bcb99f27d08bae68a2d1efc4a
```
