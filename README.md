# Top 10 España · FlixPatrol

Addon estático para Stremio/Nuvio con el Top 10 de España de:

- Netflix
- Prime Video
- Disney+
- Apple TV+
- HBO Max
- SkyShowtime

Son 12 filas: películas y series de cada plataforma. El orden es el de
FlixPatrol y las carátulas llevan el número del puesto impreso en la imagen.

## URL del addon

Una vez desplegado:

```
https://projectos-git.github.io/top10-es/manifest.json
```

Añade esa URL en Nuvio como addon. No requiere cuenta, servidor propio ni
tener el PC encendido.

## Cómo funciona

GitHub Actions ejecuta `generate.py` cada 3 horas:

1. Entra en FlixPatrol España con un navegador real (FlareSolverr) para pasar
   Cloudflare.
2. Extrae las 12 listas (6 plataformas × películas/series).
3. Busca cada título en TMDB en español para obtener sinopsis, año, géneros,
   nota y póster.
4. Descarga el póster, lo recorta a 600×900, le imprime el número del puesto
   y, si hay nota disponible, añade una insignia con la nota de FilmAffinity.
5. Publica el manifiesto, los catálogos y las imágenes en GitHub Pages.

La nota de FilmAffinity es opcional. Se busca por título y año, se exige una
coincidencia alta y se guarda en `data/filmaffinity.json`. El workflow conserva
esa caché en el repositorio y consulta como máximo 12 títulos nuevos por
ejecución, para no saturar la web. Si FilmAffinity no responde o no encuentra
el título, la carátula se queda sin insignia. Unos pocos títulos que aparecen
con otro nombre en FilmAffinity se han verificado a mano y quedan fijados en la
caché con `pinned`.

Si FlixPatrol falla, el workflow termina con error y **no reemplaza** la última
versión publicada. El addon sigue mostrando los últimos datos buenos.

Un paso `Keep scheduled workflow alive` guarda un latido cada 30 días. GitHub
desactiva los workflows programados de repos públicos tras 60 días sin
actividad; ese commit mínimo mantiene el addon actualizándose indefinidamente.

## Estado

```
https://projectos-git.github.io/top10-es/status.json
```

Incluye la hora de la última actualización, el número de títulos por catálogo,
cuántas carátulas llevan nota de FilmAffinity y los avisos de títulos que no se
pudieron emparejar con TMDB.

## Configuración del repositorio

- Secreto `TMDB_API_KEY`: clave v3 de TMDB. Es obligatoria.
- Pages: **Settings → Pages → Build and deployment → Source** debe estar en
  **GitHub Actions**.
- El token de GitHub solo se usa para subir el código; el workflow usa el
  `GITHUB_TOKEN` interno para publicar en Pages y para el latido.

## Atribución

- Rankings: [FlixPatrol](https://flixpatrol.com/). Este proyecto no está
  afiliado a FlixPatrol.
- Metadatos e imágenes: [TMDB](https://www.themoviedb.org/). Este producto usa
  la API de TMDB pero no está avalado ni certificado por TMDB.
- Notas: [FilmAffinity](https://www.filmaffinity.com/es/). No tiene API pública;
  solo se lee la nota media visible en su web, con caché y peticiones espaciadas.
- Carátulas numeradas generadas con Pillow.
- Tipografía [DejaVu Sans Bold](https://dejavu-fonts.github.io/), incluida en
  `assets/` bajo su licencia (ver `assets/LICENSE`).

## Aviso

Es un proyecto personal para ver el Top 10 en Nuvio. Los rankings y las
carátulas pertenecen a sus respectivos titulares.
