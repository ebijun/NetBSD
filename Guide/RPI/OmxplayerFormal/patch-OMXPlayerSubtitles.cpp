$NetBSD$

--- OMXPlayerSubtitles.cpp.orig
+++ OMXPlayerSubtitles.cpp
@@ -165,6 +165,9 @@
   vector<Subtitle> subtitles;
 
   int prev_now{};
+  /* set when the subtitle list, the delay or the OSD changed; replaces
+     the prev_now = INT_MAX sentinel, which a real time can collide with */
+  bool need_reset{};
   size_t next_index{};
   bool exit{};
   bool paused{};
@@ -248,7 +251,7 @@
       [&](Message::Flush&& args)
       {
         subtitles = std::move(args.subtitles);
-        prev_now = INT_MAX;
+        need_reset = true;
       },
       [&](Message::Touch&&)
       {
@@ -260,7 +263,7 @@
       [&](Message::SetDelay&& args)
       {
         delay = args.value;
-        prev_now = INT_MAX;
+        need_reset = true;
       },
       [&](Message::Stop&&)
       {
@@ -274,15 +277,16 @@
         osd = true;
         osd_stop = chrono::steady_clock::now() +
                    chrono::milliseconds(args.duration);
-        prev_now = INT_MAX;
+        need_reset = true;
       });
 
     if(exit) break;
 
     auto now = GetCurrentTime();
 
-    if(now < prev_now || (have_next && subtitles[next_index].stop <= now))
+    if(need_reset || now < prev_now || (have_next && subtitles[next_index].stop <= now))
     {
+      need_reset = false;
       Reset(now);
     }
     else if(!have_next)
@@ -437,6 +441,8 @@
           token_compress_on);
   }
 
+  /* GetOverlay() hands over ownership */
+  delete overlay;
   return text_lines;
 }
 
