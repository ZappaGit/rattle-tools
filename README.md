# rattle-tools

Pequeña herramienta (solo librería estándar de Python 3.10+) para el bucle de pruebas de Rattle descrito en `rattle/skills/rattle/SKILL.md`. Es un complemento local: no modifica el repositorio upstream de `rattle/`.

## Uso

Desde cualquier carpeta dentro del workspace de Bazel (`rattle/rattle`), o con `--root`:

```sh
R=/home/diego/lab-rattle/rattle-tools/rattle_tools.py

# Crear un crate con los cinco archivos de SKILL.md (imports incluidos)
python3 $R new sift --dir lab

# Ejecutar `.dev` y listar las metas abiertas, con su enunciado y la línea del archivo
python3 $R dev lab/sift
python3 $R dev lab/sift --only find --facts   # solo funciones que empiezan por "find"; muestra lo que cada meta puede usar

# Buscar en references/errors.md qué causa un mensaje y cómo se escribe la respuesta
python3 $R explain "open \`returns\` after \`.filter(..).count()\`"
some_command 2>&1 | python3 $R explain -
```

## Qué hace `dev`

- Ejecuta `bazel run //PKG:NAME.dev` (con `-- --only PREFIX` si se pasa `--only`).
- Muestra cada error de antt con sus metas abiertas y una pista de `errors.md` cuando reconoce el caso.
- Compara con la última ejecución del mismo target: cuántas metas se cerraron, cuántas son nuevas y cuántas siguen abiertas. Las metas se identifican por `función::meta`, no por número de línea.
- Guarda el log completo en `~/.cache/rattle-tools/`.

`.dev` **no da veredicto**. La herramienta lo repite: el veredicto es `bazel build` con código 0.

Códigos de salida: `0` sin metas abiertas, `1` con metas o errores, `2` si Bazel falló antes de comprobar nada (se imprimen las últimas líneas).

## Pruebas

```sh
cd /home/diego/lab-rattle/rattle-tools
python3 -m unittest -v test_rattle_tools.py
```

Los fixtures en `fixtures/` son salidas reales de Bazel: `dev_sift_open_goals.txt` (un crate con una meta abierta) y `dev_passing.txt` (un crate que pasa el trial). Si cambia el formato de salida de antt, actualiza primero los fixtures.

## Limitaciones

- `explain` compara palabras, así que puede proponer una fila poco relacionada. Revísala antes de aplicarla.
- Las plantillas de `new` son copias del ejemplo `sift` de SKILL.md. Si el SKILL cambia, hay que actualizar `TEMPLATES` en `rattle_tools.py`.
- No se verificó un cierre completo de metas (responder una meta y ver que pase a "closed"). La lógica de comparación está probada con pruebas unitarias.
