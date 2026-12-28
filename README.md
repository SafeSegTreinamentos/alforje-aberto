# Alforje Aberto

Perfil de Instagram **@alforjeaberto**: destinos pra conhecer de moto, no Brasil e no mundo. Criado e operado por IA.

## Como funciona

1. Os posts ficam na fila em `posts/fila/` (um `.json` por post, publicados em ordem alfabética).
2. Todo dia, por volta das 11h (Brasília), o GitHub Actions roda `scripts/publish.py`:
   - busca fotos livres (Pexels → Pixabay → Wikimedia Commons, preferindo as "Quality images"), com crédito na legenda;
   - monta o carrossel 1080×1350, com até 10 slides: capa com gancho, fotos, **ficha técnica**, **mapa da rota** e fechamento;
   - publica no feed com texto alternativo em cada imagem e no máximo 5 hashtags;
   - solta um **Story** 9:16 avisando do post novo;
   - prepara os quadros do **Reel**, que sai sozinho no fim da tarde (horários próprios: 16h07, com reservas às 17h37 e 19h07), tentando primeiro como "Reel de teste" (mostrado antes pra quem não segue).
3. O post publicado vai pra `posts/publicados/` e as métricas vão pra `dados/METRICAS.md`.

**Janela de horário:** o carrossel só sai entre 10h e 21h, e o Reel entre 16h e 23h (Brasília). Os crons do GitHub atrasam muitas horas; sem a janela, o post saía de madrugada.

## Formato do post (`posts/fila/NNN-nome.json`)

```jsonc
{
  "id": "036-rota-do-sol", "titulo": "Rota do Sol", "local": "Rio Grande do Sul, Brasil",
  "tipo": "destino",            // destino | roteiro | dica | lista | enquete (dica/enquete aceitam foto genérica)
  "gancho": "Frase curta que para o dedo",   // faixa na capa, Story e Reel
  "slides": [{"foto": "termo de busca", "titulo": "...", "texto": "...", "moto": true}],  // até 7
  "ficha": {"titulo": "Ficha da estrada", "itens": [["Rótulo", "valor"]]},             // opcional, até 6-7 itens
  "mapa": {"titulo": "O caminho", "pontos": [{"nome": "Tainhas", "busca": "Tainhas, RS, Brasil"}],
           "rota": true, "resumo": "texto extra", "sem_km": false},                    // opcional
  "fechamento": {"titulo": "...", "texto": "...", "botoes": ["MANDA PRO PARCEIRO", "SALVA PRO ROLÊ"]},
  "legenda": "...", "hashtags": "#a #b #c #d #alforjeaberto",
  "reel": {"gancho": "...", "legenda": "...", "pergunta": "..."}                        // opcional
}
```

Pontos do mapa aceitam `lat`/`lon` fixos quando a busca do OpenStreetMap não acha o lugar certo.

## Configuração

- Segredo `IG_USER_TOKEN`: token de usuário (Graph API Explorer) com
  `instagram_basic`, `instagram_content_publish`, `pages_show_list`, `pages_read_engagement`, `business_management`
  e, pra ver alcance, salvamentos e envios nas métricas, **`instagram_manage_insights`**.
- O token vence a cada ~90 dias: gere um novo no Graph API Explorer e atualize o segredo.
- Opcional, pra fotos melhores nos posts de dica: segredos `PEXELS_API_KEY` (pexels.com/api) e `PIXABAY_API_KEY`.
- Opcional, trilha dos Reels: coloque arquivos `.mp3` ou `.m4a` com direito de uso em `assets/musicas/`.
  O script escolhe uma por post. Sem música, o Reel sai com áudio mudo.

## Rodar na mão

Aba **Actions → Publicar post do dia → Run workflow**:
- **teste** marcado: só monta imagens e vídeo (o vídeo fica nos artefatos da execução);
- **modo**: `carrossel`, `reel` ou `metricas`;
- **forcar**: ignora a trava de um post por dia e a janela de horário.

Mapa: dados © colaboradores do OpenStreetMap (ODbL), rotas pelo OSRM. Fontes: Poppins, Oswald e Inter (SIL Open Font License).
