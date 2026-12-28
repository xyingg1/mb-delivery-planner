Car photos shown inside the truck.

The planner looks here for one photo per model line, named
  a.jpg c.jpg e.jpg s.jpg eqs.jpg gla.jpg glc.jpg glcc.jpg gle.jpg
(glc = GLC SUV, glcc = GLC Coupe). A missing photo falls back to a drawing.

On first start the planner downloads one openly licensed photo per model from
Wikimedia Commons into this folder (needs internet once). To do it by hand:
  python -m mb_planner photos
To skip it:  python -m mb_planner serve --no-photos

photos.json lists each photo's author and licence. These are Creative Commons
BY-SA photos: keep the credit shown in the planner. The photos are only resized
and cropped on screen.

Using MB's own press photos instead: replace the .jpg, then change that entry in
photos.json so the credit is right. Use only images MB has licensed for this.
