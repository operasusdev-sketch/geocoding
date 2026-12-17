# Geocodificação de endereços brasileiros.

<p align="center">
  <sub>Autores: Dayan Carvalho Ramos Salles de Oliveira, Alexandre Vilhena da Silva Neto, Mário Cesar Ferreira Lima Junior, Julia Stefanie Santos Mendonça, Fabiana Godoy Malaspina, Camila Arantes Ferreira Brecht D'oliveira </sub>
</p>

Recebe um CSV com endereços e devolve o mesmo CSV acrescido de latitude, longitude, a etapa que resolveu cada registro e um nível de precisão. Durante o processamento não há nenhuma chamada de rede — só na preparação das bases de referência, que acontece uma vez.

Usa duas fontes independentes:

- **CNEFE / Censo 2022 (IBGE)**, na versão padronizada pelo [ipeaGIT](https://github.com/ipeaGIT/padronizacao_cnefe), como geocodificador principal;
- **OpenStreetMap**, a partir dos extratos do [Geofabrik](https://download.geofabrik.de/south-america/brazil.html), para validação cruzada e para recuperar endereços que a CNEFE não alcança.

A independência entre as duas é o ponto central. Além de geocodificar, o script **mede a discordância entre elas**, o que permite separar um ponto confiável de um centroide disfarçado de endereço.

---

## Índice

- [Por que offline](#por-que-offline)
- [Requisitos](#requisitos)
- [Início rápido](#início-rápido)
- [Passo 1 — preparar as bases](#passo-1--preparar-as-bases)
- [Passo 2 — descobrir as colunas da sua base](#passo-2--descobrir-as-colunas-da-sua-base)
- [Passo 3 — configurar](#passo-3--configurar)
- [Passo 4 — rodar](#passo-4--rodar)
- [Colunas do resultado](#colunas-do-resultado)
- [Níveis de precisão](#níveis-de-precisão)
- [Como usar o resultado na análise](#como-usar-o-resultado-na-análise)
- [Limitações conhecidas](#limitações-conhecidas)
- [Problemas comuns](#problemas-comuns)
- [Uso programático](#uso-programático)
- [Como funciona por dentro](#como-funciona-por-dentro)
- [Créditos e licença](#créditos-e-licença)

---

## Por que offline

Recortar o campo de endereço e enviá-lo em lote a um serviço externo de geocodificação é transferência de dado pessoal para fora da instituição. Quando o lote é extraído de uma base que já seleciona pessoas por alguma condição, o atributo não desaparece ao se apagar as demais colunas: ele passa a estar no próprio critério de seleção do conjunto. Este script resolve o problema mantendo tudo na máquina — as bases de referência são obtidas uma vez, e a geocodificação em si nunca sai do computador.

Como efeito colateral, funciona em estação sem internet e é reprodutível: a mesma base, com a mesma versão das referências, devolve sempre o mesmo resultado.

---

## Requisitos

- Python 3.9 ou superior
- Disco: reserve cerca de 10 GB para as bases de referência
- Memória: 8 GB bastam para rodar; a construção da base do OSM é a etapa mais pesada

```bash
pip install duckdb pandas numpy requests pyarrow
```

Funciona em DuckDB 1.4, 1.5 e 2.x.

---

## Início rápido

```bash
# 1. ver de onde vêm as bases e o que já está presente (não acessa a rede)
python geolocaliza.py --listar-fontes

# 2. preparar as bases, numa máquina com internet (uma vez)
python geolocaliza.py --baixar

# 3. descobrir como se chamam as colunas da sua base
python geolocaliza.py --detectar-colunas minha_base.csv

# 4. editar o bloco CONFIGURAÇÃO no topo do script e rodar
python geolocaliza.py
```

---

## Passo 1 — preparar as bases

```bash
python geolocaliza.py --baixar                 # CNEFE + municípios + OSM do Brasil
python geolocaliza.py --baixar --regiao norte  # extrato menor, só da região Norte
python geolocaliza.py --baixar --sem-osm       # apenas a CNEFE
python geolocaliza.py --baixar --forcar        # refaz o cache normalizado e a base OSM
```

A preparação tem quatro etapas e **cada uma confere antes de agir**, então rodar de novo não rebaixa nem reconstrói nada:

```
[prep 1/4] CNEFE: 6 arquivo(s) ja presentes — pulando.
[prep 2/4] Tabela de municipios ja presente — pulando.
[prep 3/4] Cache normalizado do CNEFE ja existe — pulando.
[prep 4/4] Base do OpenStreetMap ja construida — pulando (o .osm.pbf nem precisa estar aqui).
```

O resultado é uma pasta `dados/`:

```
dados/
├── cnefe/              parquets do CNEFE + o cache normalizado
├── municipios_ibge.csv tabela de municípios congelada
└── osm/                osm_enderecos.parquet e osm_logradouros.parquet
```

Copie essa pasta inteira para a estação de trabalho, junto com o script. **O `.osm.pbf` pode ser apagado** depois de construída a base: só os dois parquets derivados são consultados, e isso reduz bastante o volume a transportar.

### Em execução normal

Se faltar alguma base, a execução prepara sozinha antes de começar, avisando que aquele é o único momento com rede. Se estiver tudo presente, ela passa direto:

```
✓ Bases de referencia prontas em /caminho/dados — seguindo direto, sem rede.
```

Para proibir qualquer download — o caso de uma estação que trata dado sensível — há dois freios, em ordem de precedência:

| Freio | Onde | Efeito |
|---|---|---|
| `GEOCODEBR_OFFLINE=1` | variável de ambiente | proíbe rede inclusive na preparação |
| `BAIXAR_AUTOMATICO = False` | topo do script | mesma coisa, sem depender do ambiente |

Com qualquer um dos dois ligado e base faltando, o script encerra com uma mensagem que lista o que falta e como obter — sem *traceback*.

### Sem download automático

`--listar-fontes` imprime, sem acessar a rede, a origem de cada arquivo, o destino local e se já está presente. É a listagem a apresentar à área de infraestrutura quando a estação opera em rede restrita. Os arquivos também podem ser baixados à mão e colocados nas pastas indicadas.

---

## Passo 2 — descobrir as colunas da sua base

```bash
python geolocaliza.py --detectar-colunas minha_base.csv
```

Lê o cabeçalho e uma amostra das linhas e devolve um bloco pronto para copiar:

```
[colunas]
municipio = CODMUNRES
municipio_tipo = codigo
estado =
logradouro = DS_LOGRADOURO
numero = NR_NUMERO
cep = CO_CEP
bairro = DS_BAIRRO
```

Se `municipio` vier com código IBGE, a UF e o nome do município são deduzidos e `estado` fica vazio. Se vier com o nome escrito, preencha `estado` também (aceita sigla, nome por extenso ou código de dois dígitos). A escolha entre um e outro é feita pelo **conteúdo** da coluna, não pelo título dela.

---

## Passo 3 — configurar

Abra o `geolocaliza.py` e edite o bloco **CONFIGURAÇÃO**, no topo:

```python
ARQUIVO_ENTRADA = r"dados_entrada/casos.csv"
ARQUIVO_SAIDA   = r"resultados/casos_geocodificado.csv"
PASTA_DADOS     = r""          # vazio = pasta 'dados' ao lado do script

COLUNAS = {
    "municipio":      "municipio",   # OBRIGATÓRIO
    "municipio_tipo": "nome",        # "codigo" ou "nome"
    "estado":         "uf",          # só quando municipio_tipo = "nome"
    "logradouro":     "logradouro",
    "numero":         "numero",
    "cep":            "cep",
    "bairro":         "bairro",
}

SEPARADOR = ";"
ENCODING  = "auto"               # detecta utf-8 vs latin-1

USAR_OSM           = True
LIMIAR_LOGRADOURO  = 0.85
LIMIAR_BAIRRO      = 0.85
N_CORES            = 8
RESULTADO_COMPLETO = False
BAIXAR_AUTOMATICO  = True
```

Deixe `""` no que a sua base não tiver: a cascata se adapta ao que existe. Só `municipio` é obrigatório. Vale saber o que cada campo compra:

| Campo | O que acrescenta |
|---|---|
| `logradouro` | sem ele, o melhor resultado possível é o centroide do bairro |
| `numero` | é o que separa precisão 1 de precisão 5 |
| `cep` | desambigua ruas homônimas dentro do município |
| `bairro` | sustenta o *fallback* quando o logradouro não casa |

Quem preferir não editar o script pode usar um arquivo `.ini` (`--init-config` cria um comentado, `--config arquivo.ini` roda a partir dele) ou passar tudo na linha de comando:

```bash
python geolocaliza.py --entrada x.csv --saida y.csv \
    --col-estado UF --col-municipio MUN --col-logradouro RUA --col-numero NUM
```

Ordem de precedência: linha de comando > `.ini` > bloco no topo do script.

---

## Passo 4 — rodar

```bash
python geolocaliza.py
```

A configuração é validada antes de qualquer processamento: caminhos, pasta de saída e existência real das colunas declaradas. Uma base grande leva muitos minutos, e um nome de coluna errado tem de aparecer no primeiro segundo, não no vigésimo minuto.

Outras opções úteis:

```bash
--sem-osm               # só CNEFE, sem validação cruzada
--resultado-completo    # inclui o endereço encontrado e o setor censitário
--limiar-logradouro 0.9 # mais rigoroso no casamento aproximado
--n-cores 16
--diagnostico           # audita a normalização numa amostra da CNEFE
```

---

## Colunas do resultado

O CSV de saída traz todas as colunas originais mais:

| Coluna | O que é |
|---|---|
| `lat`, `lon` | coordenada da CNEFE |
| `precisao` | 1 a 9 — ver a tabela adiante. **É a coluna que importa na análise** |
| `tipo_resultado` | código da etapa que resolveu o registro (`dn01`, `pa02`, `f04`, …) |
| `endereco_encontrado` | o endereço com que o registro casou na CNEFE |
| `logradouro_match` | nome da rua como está na CNEFE (o corrigido, quando o casamento foi aproximado) |
| `similaridade_logradouro` | similaridade Jaro-Winkler, quando houve casamento aproximado |
| `similaridade_localidade` | idem, para o bairro |
| `desvio_metros` | dispersão interna do ponto na própria CNEFE |
| `contagem_cnefe` | quantos endereços da CNEFE sustentam o ponto |
| `lat_osm`, `lon_osm` | ponto correspondente no OpenStreetMap |
| `match_osm` | `numero`, `logradouro`, `nenhum` ou `sem_ponto` |
| `dist_osm_cnefe_m` | distância entre o ponto da CNEFE e o do OSM |
| `alerta_divergencia` | `True` quando as duas fontes discordam mais de 800 m num casamento por número |
| `lat_final`, `lon_final` | **a coordenada a usar** |
| `fonte_geo` | `CNEFE`, `OSM_numero`, `OSM_logradouro`, `OSM_municipio` ou `nenhuma` |

`lat_final`/`lon_final` é a coordenada da CNEFE, exceto quando a CNEFE só alcançou um *fallback* grosseiro (precisão ≥ 6) e o OSM encontrou a rua ou o número por perto — aí vale o ponto do OSM, e `fonte_geo` registra isso.

---

## Níveis de precisão

| Precisão | Significado | Uso recomendado |
|---|---|---|
| 1 | logradouro e número exatos | ponto |
| 2 | número interpolado entre vizinhos da mesma rua | ponto |
| 3 | logradouro aproximado, número exato | ponto, com ressalva |
| 4 | logradouro aproximado, número interpolado | agregação |
| 5 | centroide do bairro (casamento aproximado) | agregação |
| 6 | centroide de CEP, bairro ou município | agregação |
| 7 | centroide de bairro sem CEP, dentro do município | agregação |
| 8 | centroide do CEP, sem município | agregação |
| 9 | centroide do município | só contagem municipal |

A fronteira prática é entre 1–4 e 5–9. De 5 para baixo não há endereço: há um centroide que ocupa o lugar de um, e muitos registros distintos compartilham exatamente a mesma coordenada.

---

## Como usar o resultado na análise

Três recomendações que decorrem do que o script mede:

**Filtre por precisão antes de qualquer análise de ponto.** Padrão de pontos, estimativa de densidade, distância a serviços — tudo isso exige `precisao <= 4`. Rodar sobre o conjunto completo produz aglomerados que são artefato do geocodificador, não fenômeno.

**Trate `precisao >= 5` como dado agregado.** Esses registros carregam a informação da área, não do domicílio. Podem entrar em análise por bairro ou município; não em análise de ponto.

**Olhe os alertas de divergência.** `alerta_divergencia = True` com precisão baixa indica endereço cuja localização as duas fontes situam em lugares distintos — geralmente rua homônima, numeração reformada ou erro de digitação. São poucos e vale inspecioná-los.

Na publicação de resultados, coordenada de registro individual não é atributo divulgável: ela identifica o domicílio. O produto divulgável é a contagem agregada, em recorte que não permita reidentificar o titular.

---

## Limitações conhecidas

- **A cobertura varia pelo país.** A CNEFE é mais completa em área urbana consolidada. Em área rural, em ocupação recente e em município pequeno, a proporção de precisão 1–2 cai bastante.
- **Endereço sem número não chega a ponto.** Sem `numero`, o teto é o logradouro, e com logradouro ruim o teto é o bairro.
- **O casamento aproximado tem limite.** O limiar de 0,85 foi calibrado empiricamente: abaixo disso ruas diferentes começam a casar entre si (`AV CEARA` e `AV GETULIO VARGAS` dão 0,79). Baixá-lo aumenta a cobertura às custas de erro silencioso.
- **O OSM é mapeamento colaborativo.** Cobertura desigual e sem versão formal: o extrato corresponde ao estado do mapa na data do download, que convém registrar junto aos resultados.
- **O erro de posição não é aleatório.** Ele é maior onde o cadastro é pior, o que costuma coincidir com área de maior vulnerabilidade. Em modelo espacial isso é erro de medida diferencial, não ruído — e enviesa na direção de subestimar o que se quer estimar.

---

## Problemas comuns

**`FileNotFoundError` listando bases faltando.** Falta preparar, ou um dos freios está ligado. Rode `--listar-fontes` para ver o que falta e `--baixar` numa máquina com internet.

**`COLUNAS DECLARADAS QUE NAO EXISTEM`.** O nome informado não está no CSV. Rode `--detectar-colunas` e confira a lista impressa.

**Acentuação corrompida no resultado.** O arquivo foi lido com o encoding errado. `ENCODING = "auto"` resolve a maioria dos casos; se não, force `"latin-1"` ou `"cp1252"`. O script também repara texto que chegou com dupla codificação.

**Muitos registros em precisão 9.** Normalmente o logradouro está vazio, preenchido com `0`, ou só com números. O log avisa logo no início quantos registros estão nessa situação.

**`NameError` ao colar o script no interpretador.** O arquivo foi feito para sobreviver a isso: dentro de funções, as linhas de separação contêm `#` em vez de ficarem em branco, porque no prompt `>>>` uma linha em branco encerra o bloco. Se você editar o script, mantenha a convenção. De todo modo, o certo é rodar como arquivo.

---

## Uso programático

```python
from geolocaliza import geocode_csv, executar_pipeline, definir_campos
from geolocaliza import preparar_dados, dados_prontos, listar_fontes

# preparação (idempotente — não faz nada se já estiver tudo pronto)
if not dados_prontos():
    preparar_dados()

# CSV inteiro
geocode_csv("entrada.csv", "saida.csv",
            col_estado="UF", col_municipio="MUNICIPIO",
            col_logradouro="LOGRADOURO", col_numero="NUMERO")

# ou um DataFrame que você já tem em memória
campos = definir_campos(estado="UF", municipio="MUN",
                        logradouro="RUA", numero="NUM", cep="CEP", localidade="BAIRRO")
res = executar_pipeline(df, campos, usar_osm=True)
```

---

## Como funciona por dentro

**Normalização simétrica.** A mesma função normaliza o endereço de entrada, a CNEFE e o OSM: maiúsculas, sem acento, tipos de logradouro e honoríficos abreviados de forma idêntica (`AVENIDA` → `AV`, `DOUTOR` → `DR`). Como os três lados passam pelo mesmo tratamento, o casamento é por igualdade, e não por heurística de comparação.

**Cascata de 21 etapas.** Da chave mais específica (município + logradouro + número + CEP + bairro) à mais genérica (só município). Cada etapa insere no máximo uma linha por registro, e os registros resolvidos saem da fila — a tabela de trabalho encolhe a cada passo, o que mantém o custo controlado em base grande.

**Interpolação.** Quando o número exato não existe na CNEFE, a posição é ponderada por `1/|Δnúmero|` entre os oito números mais próximos da mesma rua.

**Casamento aproximado.** Jaro-Winkler contra os valores **distintos** de logradouro e bairro do município, não contra cada endereço — o que reduz o custo em capitais de ordens de grandeza. Textos com menos de cinco caracteres e textos sem nenhuma letra ficam de fora: um logradouro `0` casaria 1,000 com o `0` que a própria CNEFE usa para logradouro ausente.

**Validação cruzada.** Para cada ponto da CNEFE, procura no OSM a mesma rua (e número) e fica com o candidato mais próximo, dentro de uma caixa geográfica — o que evita o produto cartesiano das ruas homônimas do país. A distância é calculada por haversine em SQL, de modo que a extensão espacial do DuckDB só é necessária para construir a base, nunca para consultá-la.

**Cache normalizado.** Os parquets da CNEFE são normalizados uma vez por release e guardados ao lado dos originais. É o que torna a segunda execução muito mais rápida que a primeira.

---

## Créditos e licença

Desenvolvido no Núcleo de Governança de Dados (NGD), DAENT/SVSA, Ministério da Saúde.

Autores: Alexandre Neto, Dayan Oliveira e Mario Cesar.

Dados de referência, com suas próprias licenças:

- **CNEFE — Censo 2022**, IBGE, dados abertos, empacotado por [ipeaGIT/padronizacao_cnefe](https://github.com/ipeaGIT/padronizacao_cnefe)
- **Malha de municípios**, IBGE, API de Localidades, dados abertos
- **OpenStreetMap**, © colaboradores do OpenStreetMap, sob [ODbL](https://www.openstreetmap.org/copyright) — o uso dos dados derivados exige atribuição


