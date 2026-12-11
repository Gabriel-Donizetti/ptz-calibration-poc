# Initial Position

Alguns painéis Hikvision oferecem a operação de gravação abaixo, com `P`
maiúsculo no nome do recurso:

```text
PUT /ISAPI/PTZCtrl/channels/1/homePosition
```

O manual de Network Speed Dome descreve Initial Position como a origem das
coordenadas PTZ e permite personalizá-la.
[Manual oficial, seção 5.4.3](https://assets.hikvision.com/prd/public/all/doc/m000005850/UD14905B-D_Baseline_User-Manual-of-Network-Speed-Dome_V5.6.12_20221222.pdf#page=78).

A POC identificou essa operação lendo o JavaScript do próprio painel do
equipamento. Um GET nesse recurso pode retornar `methodNotAllowed`; isso não
determina se um PUT seria aceito. A presença de uma função no SDK também não
substitui um teste de aceitação no firmware.

Este repositório não inclui dados de equipamentos reais nem uma função que
grave Initial Position. O efeito sobre o Pan/Tilt retornado por `/status`, os
presets e o controlador externo precisa ser verificado separadamente. O menu
apenas aponta para esta documentação e não altera a câmera.
