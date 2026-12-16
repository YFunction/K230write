# Calligraphy font

`DuanNingCaoShu-2.ttf` is the brush-calligraphy font used by the custom-text
writing pipeline (`writeapi/generate_vision_collection.py`) and the caoshu
renderer. The image-to-trajectory flow needs this file; without it the custom
writing feature cannot render its source image.

The file is a project-supplied third-party font. Before publishing this
repository or distributing it to other users, confirm that the font licence
allows that distribution. If it does not, remove this file on the deployed
board and arrange an alternative font with the required permissions.
