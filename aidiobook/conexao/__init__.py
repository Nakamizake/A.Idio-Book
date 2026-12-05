"""Conectar o celular (1.4.0): a unica parte do app que escuta fora do 127.0.0.1.

Desligado por padrao (`app.yaml: celular.permitir`). Ligado, sobe um segundo
servidor, HTTPS, na rede da casa. As travas, cada uma num modulo:

- `rede`: so atende IP de rede PRIVADA (192.168.x, 10.x, 172.16-31.x). Nada
  que venha da internet passa, mesmo com porta aberta no roteador.
- `certificado`: o PC tem um certificado proprio, e a impressao digital dele
  vai no QR. O celular confere essa impressao em toda conexao — um outro
  aparelho na mesma rede fingindo ser o PC e recusado.
- `pareamento`: celular so entra com um codigo de uso unico, que so aparece
  na tela do PC e vale poucos minutos. Depois disso usa um token proprio, que
  o PC guarda so como hash e pode revogar.
- `servidor`: so expoe o CATALOGO, por `book_id`. Nenhuma rota recebe ou
  devolve caminho de arquivo — o celular nao tem como pedir uma pasta que ele
  nao escolheu mostrar.
"""
