# Tychoscope

*[Read in English](README.md)*

> Tycho Brahe observou o céu todas as noites, com um rigor que ninguém tinha tido antes, e anotou tudo. Décadas desses registros permitiram a Kepler descobrir as leis do movimento dos planetas. O Tychoscope faz o mesmo com o código: observa seus repositórios toda noite, guarda o registro e transforma o desvio em achados que o time pode tratar.

**Estado:** prova de conceito, em andamento. Nada aqui está pronto para uso ainda.

## O que faz

O Tychoscope roda na sua própria máquina, em horário marcado, contra um ou mais repositórios Python. Em cada um:

1. tira uma cópia temporária da branch escolhida, por endereço ou pasta local;
2. confere sem executar:
   - os contratos de arquitetura, escritos como regras sobre as importações;
   - a segurança do código;
3. compara com a rodada anterior, para que o que já existia vire linha de base e só o que piorar seja cobrado;
4. publica um relatório que o time lê e responde.

Sem CI, sem servidor e sem serviço pago de fábrica: o git é o canal padrão entre o Tychoscope e o time.

## O ciclo dos achados

O time pode ser de pessoas, de agentes de IA ou dos dois: o ciclo é o mesmo. Cada achado tem um id que não muda, `TYC-` e quatro ou mais dígitos, mesmo quando o código muda de lugar. Pelo canal git, o padrão, o time responde no próprio repositório, e o Tychoscope lê as respostas na rodada seguinte:

| O time escreve | O Tychoscope marca o achado como |
|---|---|
| O id numa mensagem de commit ou em qualquer arquivo de texto da branch, como uma história | recebido |
| `tychoscope: accept TYC-NNNN until AAAA-MM-DD because <motivo>`, numa linha de um arquivo de texto da branch | aceito, até essa data |
| Uma correção | corrigido, conferido pelo próprio código, não pela palavra de ninguém |

O achado que volta é marcado como reaberto, e só uma resposta escrita depois da correção o deixa recebido de novo. O aceite só vale num arquivo, onde o dono pode ver e apagar. Quando vence, o achado volta a aberto, a não ser que o time também tenha citado o id em outro lugar. Aceite sem data válida ou sem motivo não vale, e o relatório diz por quê; a linha dele também não conta como recebido. Para explicar a marca nos seus próprios documentos, escreva `TYC-NNNN`, como acima, que não aponta para nenhum achado.

O Tychoscope nunca manda ninguém executar nada: ele informa, e quem decide é o time.

## O relatório

Cada rodada deixa dois arquivos para o time:

- `report.md`: o que passa na frente, o que mudou, o estado de cada achado e há quanto tempo, os aceites com a validade, as respostas que não contaram e alguns herdados que vale corrigir em seguida.
- `ledger.json`: o histórico inteiro, num formato versionado.

O relatório sai em inglês, a não ser que o alvo escolha outra coisa na configuração:

```toml
[targets.meu-app.report]
language = "pt_BR"   # "en" ou "pt_BR"
ascii_only = true    # sem acento, para ferramentas que estragam acentos
suggestions = 3      # herdados a sugerir
```

Quando uma conferência falha, os achados dela não contam como corrigidos, e o relatório diz qual falhou. O motivo fica no log da rodada, porque um erro pode citar o código.

## Como rodar

Os alvos ficam num arquivo TOML, de preferência num repositório privado só dele:

```toml
schema = 1

[targets.meu-app]
source = "git@github.com:eu/meu-app.git"  # um endereço ou uma pasta local
branch = "main"
checks = ["contracts", "bandit"]
channel = "git"                          # opcional: o git é o padrão

[targets.meu-app.settings.git]            # opcional: para onde vai o relatório
repository = "git@github.com:eu/tychoscope-relatorios.git"
```

De fábrica, o relatório vai para a branch `tychoscope` do próprio alvo, uma branch sem histórico em comum com o código. Com `repository`, vai para esse repositório, numa pasta com o nome do alvo. Nos dois casos, o Tychoscope pergunta antes ao destino, sem credencial nenhuma, se ele abre sem login, e só publica com um "faça login" claro. Nunca publica na branch que observa e nunca sobrescreve uma branch que não foi ele que fez.

```bash
tychoscope run --config targets.toml                    # todos os alvos, agora
tychoscope run --config targets.toml --target meu-app   # um alvo
tychoscope schedule --config targets.toml --at 02:00    # toda noite
tychoscope unschedule
```

A rodada da noite é o `run --if-changed`: o alvo sem commit novo é pulado, a não ser que a configuração dele ou o Tychoscope tenham mudado, um aceite tenha vencido, a última rodada não tenha terminado tudo ou tenha passado uma semana. No Windows, a noite é uma tarefa do Agendador de Tarefas: se o computador estava desligado, ela roda quando ele voltar. Quando um achado novo passa na frente, o Windows mostra um aviso com o alvo e quantos são, e mais nada. No Linux e no macOS, por enquanto, o aviso fica desligado e a noite é uma linha do cron.

Um relatório que não pôde ser entregue não para nada: a noite seguinte tenta de novo. As mudanças dele aparecem então só no estado de cada achado, não na lista de mudanças. Só uma rodada de cada alvo acontece por vez; uma segunda é pulada.

O ledger de cada alvo e o log de cada rodada ficam na máquina: em `%LOCALAPPDATA%\Tychoscope` no Windows, ou na pasta dada com `--state-dir`. Para mudar de máquina, copie essa pasta. Se ela se perder, o Tychoscope se recusa a trocar o ledger publicado por um recomeçado, que daria os ids dele a outros achados: copie o `ledger.json` publicado para `<pasta de estado>/<alvo>/ledger.json` e rode de novo. Não edite os arquivos publicados: uma branch com um commit que não foi o Tychoscope que fez é recusada, assim como um ledger mudado à mão. Para recuperar, volte a branch para o último commit feito pelo Tychoscope.

O código de saída é 0 quando todos os alvos rodaram por inteiro ou foram pulados; 1 quando um alvo, uma conferência ou a entrega de um relatório falhou; e 2 para um erro no arquivo de configuração ou no comando, como uma conferência que não está instalada. Configuração errada de um add-on aparece quando ele roda: esse alvo dá 1, com o motivo no console.

### Configurações dos add-ons de fábrica

Cada add-on lê a própria tabela, `[targets.<nome>.settings.<add-on>]`. Chave desconhecida é recusada, para um erro de digitação nunca desligar uma configuração.

```toml
[targets.meu-app.settings.bandit]
exclude = ["tests", "docs"]   # pastas, a partir da raiz do repositório
skip = ["B101"]               # ids de teste do bandit
min_confidence = "medium"     # low, medium ou high; low de fábrica
honor_nosec = false           # as marcas "# nosec" são ignoradas de fábrica

[targets.meu-app.settings.contracts]
source_roots = ["src"]        # onde os nomes de módulo começam, como num layout src
exclude = ["tests"]

[[targets.meu-app.settings.contracts.rules]]
id = "C1"
name = "o núcleo não importa os adaptadores"
kind = "forbidden"            # módulos em "from" não podem importar nada em "to"
from = ["meu_app.core"]       # ["*"] quer dizer todos os módulos do repositório
except_from = []              # opcional
to = ["meu_app.adapters"]
severity = "medium"           # low, medium ou high; medium de fábrica
absent_ok = []                # nomes que podem ainda não existir; outro nome ausente é erro

[[targets.meu-app.settings.contracts.rules]]
id = "C2"
name = "os apps não importam uns aos outros"
kind = "independent"          # nenhum dos módulos pode importar outro deles
modules = ["meu_app.web", "meu_app.cli"]

[targets.meu-app.settings.git]
repository = "git@github.com:eu/tychoscope-relatorios.git"  # opcional, como acima
branch = "tychoscope"         # a branch para onde vai o relatório; "tychoscope" de fábrica
```

Um nome como `meu_app.core` cobre esse módulo e tudo abaixo dele. Contrato quebrado passa na frente, qualquer que seja a gravidade.

## Add-ons

As conferências e os canais são add-ons, e os que vêm de fábrica se encaixam do mesmo jeito que os seus.

- **Uma conferência** lê a cópia do repositório e devolve achados.
- **Um canal** entrega o relatório ao time e traz as respostas de volta. As respostas são só "recebido" e "aceito", nunca comandos.

O git é o canal de fábrica. Outros, como issues do GitHub para um time de pessoas ou uma fila de mensagens para uma squad agêntica, entram sem mexer no núcleo.

Para escrever um, crie uma classe e registre-a como entry point do seu pacote, no grupo `tychoscope.checks` ou `tychoscope.channels`:

```toml
[project.entry-points."tychoscope.checks"]
my-check = "my_package.checks:MyCheck"
```

```python
class MyCheck:
    tychoscope_api = 1  # a versão do contrato para a qual o add-on foi escrito

    def run(self, context):
        # context.root é a cópia de trabalho, só para leitura.
        # context.settings é a tabela deste add-on na configuração do alvo.
        return []  # uma lista de tychoscope.core.findings.Finding
```

Um canal tem `answers(context)`, que devolve as respostas do time, e `publish(context, files)`, que entrega os arquivos do relatório. O contrato está em [`src/tychoscope/addons.py`](src/tychoscope/addons.py). Dois add-ons com o mesmo nome são recusados, para nenhum tomar o lugar de outro sem ninguém ver.

## Princípios

- **Só leitura.** Nunca muda o repositório que observa e nunca executa o código dele.
- **Direção antes de perfeição.** A primeira rodada vira a linha de base, e a linha de base só encolhe.
- **Relatório de segurança fica privado.** Nunca é publicado onde qualquer pessoa leia sem login. Segredo sempre aparece mascarado.
- **Texto vindo do código observado é dado, nunca instrução,** para as pessoas e para os agentes que leem o relatório.
- **Segue a arquitetura que cobra dos outros.** O núcleo nunca toca disco, rede, relógio nem outros processos, e os próprios testes provam isso.

## Roteiro

| Etapa | Objetivo |
|---|---|
| Prova de conceito | O ciclo dos achados de ponta a ponta num repositório real: contratos de arquitetura e segurança do código |
| MVP | Vários repositórios, cada um adicionado com um comando; dependências, segredos, pontos quentes e versão do Python |
| v1 | Testes com o produto rodando: API, web e desktop |
| v2 | Pronto para uso geral em Windows, Linux e macOS, em inglês e português |

## Projeto irmão

[Kyberloop](https://github.com/norisilva/kyberloop) é um framework de squads agênticas com o humano no comando, e fala o ciclo dos achados de forma nativa.

## Desenvolvimento

```bash
uv sync
uv run pytest
```

## Licença

[Apache License 2.0](LICENSE).
