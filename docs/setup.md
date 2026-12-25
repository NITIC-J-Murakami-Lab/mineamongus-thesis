# 導入のくわしい手順

[README](../README.md) の「導入」の前に要る準備と、つまずきやすいところをまとめたもの。
どちらの環境も x86-64（amd64）が要る。公式のイメージは、展開すると約 7.8 GB になる。

## 研究室の VM の準備

VM は Ubuntu 24.04 を想定している。`<ユーザー名>` と `<VM の IP>` は自分のものに替える。

1. 自分の PC から VM に入る

   ```bash
   ssh <ユーザー名>@<VM の IP>
   ```

2. Docker などを入れる。終わったら、一度 SSH を抜けて入り直す（`sudo` なしで `docker` が使えるようになる）

   ```bash
   sudo apt update && sudo apt install -y docker.io git tmux zip && sudo usermod -aG docker $USER
   ```

3. tmux を開き、以降はこの中で作業する。SSH が切れても作業は続き、`tmux attach -t mine` で戻れる（操作は [run_game.md](run_game.md) の ②）

   ```bash
   tmux new -s mine
   ```

- VM を再起動したときにコンテナも自動で動かすなら、README の `docker run` に `--restart unless-stopped` を足す。
- VM やその管理画面を、インターネットに直接公開しない。学外から使うときは、管理者の許可を得た VPN などを通す。

## 自分の PC の準備（Windows）

`scripts/deploy.sh` が bash のスクリプトなので、WSL2 の Ubuntu を使う。Linux の PC なら、Docker と git だけ入れればよい。

1. 管理者の PowerShell で WSL2 を入れ、PC を再起動する

   ```powershell
   wsl --install -d Ubuntu
   ```

2. [Docker Desktop](https://www.docker.com/products/docker-desktop/) を入れて起動し、Settings → Resources → WSL integration で Ubuntu をオンにする

3. Ubuntu のターミナルを開く。README のコマンドは、PowerShell ではなくここで打つ

- リポジトリは `/mnt/c/...` ではなく、Ubuntu のホーム（`~`）に clone する。Windows 側で clone すると、改行コードが変わって `deploy.sh` が動かないことがある。
- 試合中に PC がスリープすると止まるので、スリープを切っておく。
- PC を再起動したあとは、Docker Desktop を起動してから `docker start mineamongus2` でコンテナを動かす。

## コンテナの中の準備

- **API キー**：`scripts/.env` の `OPENAI_API_KEY=` の右に書く。`nano` がなければ `apt update && apt install -y nano` で入れる。
- **会議サーバーの環境（`deepagents`）**：公式のイメージには入っていないので、試合の環境（`mineland`）とは分けて作る。作るのは初回だけ。
- **ターミナル 2 の `export`**：`docker exec` で入ると、画面（`DISPLAY`）と Python・Node.js の場所（`PATH`）が引き継がれないので、入るたびに打つ。

## 困ったとき

| 症状 | 見るところ |
|---|---|
| `getUniformLocation ... null` | `export DISPLAY=:1` を打ったか |
| 描画が共有メモリのエラーで止まる | コンテナを `--shm-size=4g` 付きで作ったか |
| `FileNotFoundError: 'node'` | README の「試合を回す」にある `export ... PATH=...` を打ったか |
| 会議サーバーにつながらない | ターミナル 1 のサーバーが動いているか。同じコンテナの中か |
| ポート 25565 やワールドがぶつかる | 1 つのコンテナで 2 試合を同時に回していないか |
