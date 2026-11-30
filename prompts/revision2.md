Okay - let's take a sprint to focus on creative and visual quality. 
I want to dramatically reconsider our approach because the comics do not currently feel like real comics.

I have created an API key with fal.ai
Let's use that for our final renders, and possibly even for simpler steps earlier in the pipeline, like for storyboard sketches, concept exploration, blocking/framing, etc... I think it will no longer work to have "models" of characters and props and to try to use those in the renderings. They might be valuable to have on hand for reference, but it's just way to flat and repetitive and does not carry a reader throught he comic with visual interest.

Please take a sprint to think through the entire creative workflow and help me stage it out in a way that will be successful.
I also want to make sure the early parts of our pipeline will be reusable if we swap to a video-based rendering phase. So same story, same beats, and probably even same blocking/storyboarding/framing... just adding a bit of motion and editing. 

For this sprint, consider it a research spike where we explore the generative pipeline itself. You can create research agents to explore the creative process involved in creating visual media. 

Here are some concrete notes from a little bit of research I did by buying some comics and looking through them: 

1. Our backgrounds are too high-fidelity. Real comics are far more "notional" or "impressionist" with backgrounds (I do not mean the high-art word impressionist, I just mean "they simply give the impression of the set/scene in the background"). A few pen strokes, a monochrome color, greyscale even, blurry, rough-sketch, very very little detail if any...
2. Every frame shuold be custom drawn unless there is serious overlap with a prior. Even if the framing is the same, the expressions on character faces, etc should be distinct.
3. We need to pay way more attention to left-to-right and top-down for speach. Our current version does not help the reader know the order in which to read the frame's text.
4. A common visual style for "stage notes" or other "contextualizing" words - like "Later, in the batcave..." might be in a common yellow-background sub-rectangle... 
5. Similar to characters being custom-drawn every frame, we want to see the interfaces more. We are showing a technical product after all, and this should be front-and-center when it needs to be.
6. It might help to have a character bio for each speaking character, perhaps in the appendix. This can be part of our intermediate markdowns, along with a sorta "sketchbook dossier" page - a few different poses, and some lowfi "pose only" renderings. 
7. If we really want to lean into reusable assets that are composable, then I think we might expore creating a library of architypes and personas, or possibly even produce a simple generative pipeline for characters-in-poses. Something like a simple actual-3d model with support for cameras & lighting and our pipeline would manipulate this 3d scene and then render it. Maybe this is overthinking it - but this feels like a more useful and edit-ready way. Please explore. 
8. Let's standardize on fal.ai for all visual rendering work. You can start with the cheapest models and instead explore creativity and expression in prompting, etc.

The "spike" nature of this sprint means I want you to primarily explore, research, and reason through a realistic creative pipeline and produce sample outputs. Make a new directory called "creativity-spike" and put your outputs there. I want a very visual set ouf outputs that can help me decide how to steer the project.

(added in claude code mid-sprint)
Oh - please also consider: the 3d model with rigging, pose, camera, etc.. COULD be simply a highly simplified model that is just used for overall composition and blocking/staging -
  we could use it to grab a render that we prompt fal.ai with for the final frame.
