# pdocx

Ghosttyの中でDOCXを印刷レイアウトで読むためのCLIです。ページ単位で表示し、拡大したまま上下左右に移動できます。

## 起動

macOSでPython 3.9以降、LibreOffice、Poppler（`pdfinfo`、`pdftoppm`、`pdftocairo`）を使います。ダークとセピアにはPillow、写真の表示範囲の取得にはlibrsvg（`rsvg-convert`）を使います。Homebrewで不足しているものだけインストールしてください。

```sh
brew install python poppler pillow librsvg
brew install --cask libreoffice
```

Ghosttyでこのディレクトリに移動し、次のように実行します。ファイル名はドラッグ＆ドロップでも入力できます。

```sh
./pdocx "報告書.docx"
./pdocx -w -p 2 "報告書.docx"
```

起動時は1ページ全体を表示します。本文を大きく読みたい場合は `-w`、途中から読みたい場合は `-p ページ番号` を指定します。tmuxやscreenの外で直接実行してください。

## カラーテーマ

既定の `auto` はmacOSの外観に合わせてライトとダークを切り替えます。閲覧中も約3秒ごとに外観を確認します。Ghosttyの配色は変更しません。

| テーマ | ページの配色 |
| --- | --- |
| `auto` | macOSの外観に連動 |
| `light` | PDFの元の配色 |
| `dark` | 青みのある濃いグレーの紙に、明るいグレーの文字 |
| `sepia` | クリーム色の紙に、焦げ茶色の文字 |

閲覧中に `t` を押すと、現在の配色からライト → ダーク → セピア → ライトの順に切り替わります。`a` で自動に戻ります。ページ、倍率、スクロール位置は変わりません。

```sh
./pdocx --theme dark "報告書.docx"
./pdocx -w --theme sepia "報告書.docx"
```

毎回同じ配色で開くには、シェルで `export PDOCX_THEME=sepia` のように指定します。`--theme` が優先されます。Pillowを利用できない環境では `auto` はライトになります。

ダークとセピアでも、写真はライト表示と同じ色で表示します。トリミングや回転を反映し、本文やキャプション、図表にはテーマを適用します。テーマを指定したPNG出力でも同じ処理を使います。

写真かどうかは、埋め込み画像の明暗の幅と隣り合う画素の変化から推定します。明暗の差が小さい写真や、複雑なイラスト、スクリーンショットでは誤判定することがあります。文書全体の元の配色は `light` で確認できます。

## 操作

| キー | 動作 |
| --- | --- |
| → / ←、n / p、PageDown / PageUp | 次のページ / 前のページ |
| w / f | 画面幅に合わせる / 1ページ全体に戻す |
| t / a | テーマを切り替える / macOSの外観に連動する |
| + または = / - | 拡大 / 縮小 |
| ↓ / ↑、j / k、ホイール | 上下にスクロール。端まで進むと隣のページへ移動 |
| Space / b | 画面の約9割ずつ進む / 戻る |
| h / l | 左 / 右へスクロール |
| g / G | 先頭 / 最終ページ |
| q または Ctrl+C | 終了 |

下段はページ番号、表示モード、倍率、スクロール位置です。倍率の基準はページ全体（page）または画面幅（width）です。メモリ使用量を抑えるため、画像の長辺を8192px、面積を約1600万画素までに制限します。

## 仕組みと制約

- 入力ファイルを一時ディレクトリにコピーし、専用プロファイルのLibreOfficeでPDFに変換します。Popplerで必要なページだけPNGに描画し、[Kitty graphics protocol](https://sw.kovidgoyal.net/kitty/graphics-protocol/) でGhosttyに送ります。スクロール時は同じ画像の表示範囲だけを変更します。
- 変換はローカルで行い、通常終了時に作業ファイルを削除します。元のDOCXは編集しません。画像表示のため、本文のテキスト選択・検索には対応していません。
- レイアウトはLibreOfficeのPDF出力に従います。Microsoft Wordとの組版の違いやフォントの置き換えで、折り返しや改ページが変わる場合があります。文書で指定した日本語フォントがMacにあることを確認してください。
- 端末上で画像が表示されない場合は、Ghosttyの `image-storage-limit` が0になっていないか確認してください。暗号化されたDOCXは対象外です。

## PNG出力

```sh
./pdocx -p 2 --png page-2.png "報告書.docx"
./pdocx --theme dark --png dark.png "報告書.docx"
```

指定したページ全体を144dpi相当で保存して終了します。PNGは `--theme` を指定した場合だけ配色を変更し、通常は外観や `PDOCX_THEME` にかかわらず元の配色を維持します。既存ファイルは上書きしません。Ghostty以外からも実行できます。

## テスト

```sh
python3 -B -m unittest discover -s tests -v
PDOCX_TEST_FILE="/path/to/縦向き2ページ.docx" python3 -B -m unittest discover -s tests -v
```

環境変数を指定すると、A4縦で内容の異なる2ページ以上の文書を使って、疑似端末へのPNG送信、ページ移動、拡大、スクロール、リサイズ、終了後に端末設定が元に戻ること、入力ファイルが変更されていないことを確認します。

## ライセンス

[MIT License](LICENSE)
