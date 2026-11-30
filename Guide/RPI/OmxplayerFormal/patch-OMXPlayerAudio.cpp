$NetBSD$

--- OMXPlayerAudio.cpp.orig
+++ OMXPlayerAudio.cpp
@@ -53,6 +53,7 @@
   pthread_cond_init(&m_audio_cond, NULL);
   pthread_mutex_init(&m_lock, NULL);
   pthread_mutex_init(&m_lock_decoder, NULL);
+  pthread_mutex_init(&m_lock_decoder_ptr, NULL);
 }
 
 OMXPlayerAudio::~OMXPlayerAudio()
@@ -63,6 +64,7 @@
   pthread_cond_destroy(&m_packet_cond);
   pthread_mutex_destroy(&m_lock);
   pthread_mutex_destroy(&m_lock_decoder);
+  pthread_mutex_destroy(&m_lock_decoder_ptr);
 }
 
 void OMXPlayerAudio::Lock()
@@ -176,6 +178,12 @@
   if(!m_omx_reader->IsActive(OMXSTREAM_AUDIO, pkt->stream_index))
     return true; 
 
+  /* After a failed re-open the codec or the decoder is NULL.  Drop the
+     packet instead of returning false, which would retry it forever;
+     the main thread exits on Error(). */
+  if(!m_player_error || !m_pAudioCodec || !m_decoder)
+    return true;
+
   int channels = pkt->hints.channels;
 
   unsigned int old_bitrate = m_config.hints.bitrate;
@@ -207,11 +215,11 @@
 
     m_player_error = OpenAudioCodec();
     if(!m_player_error)
-      return false;
+      return true;
 
     m_player_error = OpenDecoder();
     if(!m_player_error)
-      return false;
+      return true;
   }
 
   CLog::Log(LOGINFO, "CDVDPlayerAudio::Decode dts:%.0f pts:%.0f size:%d", pkt->dts, pkt->pts, pkt->size);
@@ -298,6 +306,8 @@
     }
     else if(!omx_pkt && !m_packets.empty())
     {
+      /* a packet popped after Flush() was queued after it */
+      m_flush = false;
       omx_pkt = m_packets.front();
       m_cached_size -= omx_pkt->size;
       m_packets.pop_front();
@@ -416,7 +426,8 @@
 {
   bool bAudioRenderOpen = false;
 
-  m_decoder = new COMXAudio();
+  /* fully initialise the decoder before publishing it to the main thread */
+  COMXAudio *decoder = new COMXAudio();
 
   if(m_config.passthrough)
     m_passthrough = IsPassthrough(m_config.hints);
@@ -427,14 +438,13 @@
   if(m_passthrough)
     m_hw_decode = false;
 
-  bAudioRenderOpen = m_decoder->Initialize(m_av_clock, m_config, m_pAudioCodec->GetChannelMap(), m_pAudioCodec->GetBitsPerSample());
+  bAudioRenderOpen = decoder->Initialize(m_av_clock, m_config, m_pAudioCodec->GetChannelMap(), m_pAudioCodec->GetBitsPerSample());
 
   m_codec_name = m_omx_reader->GetCodecName(OMXSTREAM_AUDIO);
   
   if(!bAudioRenderOpen)
   {
-    delete m_decoder; 
-    m_decoder = NULL;
+    delete decoder;
     return false;
   }
   else
@@ -451,53 +461,104 @@
     }
   }
   // setup current volume settings
-  m_decoder->SetVolume(m_CurrentVolume);
-  m_decoder->SetMute(m_mute);
-  m_decoder->SetDynamicRangeCompression(m_amplification);
+  decoder->SetVolume(m_CurrentVolume);
+  decoder->SetMute(m_mute);
+  decoder->SetDynamicRangeCompression(m_amplification);
+
+  pthread_mutex_lock(&m_lock_decoder_ptr);
+  m_decoder = decoder;
+  pthread_mutex_unlock(&m_lock_decoder_ptr);
 
   return true;
 }
 
 bool OMXPlayerAudio::CloseDecoder()
 {
-  if(m_decoder)
-    delete m_decoder;
-  m_decoder   = NULL;
+  /* unpublish first: waits for a main thread call that is using it */
+  pthread_mutex_lock(&m_lock_decoder_ptr);
+  COMXAudio *decoder = m_decoder;
+  m_decoder = NULL;
+  pthread_mutex_unlock(&m_lock_decoder_ptr);
+
+  if(decoder)
+    delete decoder;
   return true;
 }
 
 double OMXPlayerAudio::GetDelay()
 {
+  double ret = 0;
+  pthread_mutex_lock(&m_lock_decoder_ptr);
   if(m_decoder)
-    return m_decoder->GetDelay();
-  else
-    return 0;
+    ret = m_decoder->GetDelay();
+  pthread_mutex_unlock(&m_lock_decoder_ptr);
+  return ret;
 }
 
 double OMXPlayerAudio::GetCacheTime()
 {
+  double ret = 0;
+  pthread_mutex_lock(&m_lock_decoder_ptr);
   if(m_decoder)
-    return m_decoder->GetCacheTime();
-  else
-    return 0;
+    ret = m_decoder->GetCacheTime();
+  pthread_mutex_unlock(&m_lock_decoder_ptr);
+  return ret;
 }
 
 double OMXPlayerAudio::GetCacheTotal()
 {
+  double ret = 0;
+  pthread_mutex_lock(&m_lock_decoder_ptr);
   if(m_decoder)
-    return m_decoder->GetCacheTotal();
-  else
-    return 0;
+    ret = m_decoder->GetCacheTotal();
+  pthread_mutex_unlock(&m_lock_decoder_ptr);
+  return ret;
 }
 
 void OMXPlayerAudio::SubmitEOS()
 {
+  pthread_mutex_lock(&m_lock_decoder_ptr);
   if(m_decoder)
     m_decoder->SubmitEOS();
+  pthread_mutex_unlock(&m_lock_decoder_ptr);
 }
 
 bool OMXPlayerAudio::IsEOS()
 {
-  return m_packets.empty() && (!m_decoder || m_decoder->IsEOS());
+  bool ret;
+  Lock();
+  ret = m_packets.empty();
+  UnLock();
+  pthread_mutex_lock(&m_lock_decoder_ptr);
+  ret = ret && (!m_decoder || m_decoder->IsEOS());
+  pthread_mutex_unlock(&m_lock_decoder_ptr);
+  return ret;
+}
+
+void OMXPlayerAudio::SetVolume(float fVolume)
+{
+  pthread_mutex_lock(&m_lock_decoder_ptr);
+  m_CurrentVolume = fVolume;
+  if(m_decoder)
+    m_decoder->SetVolume(fVolume);
+  pthread_mutex_unlock(&m_lock_decoder_ptr);
+}
+
+void OMXPlayerAudio::SetMute(bool bOnOff)
+{
+  pthread_mutex_lock(&m_lock_decoder_ptr);
+  m_mute = bOnOff;
+  if(m_decoder)
+    m_decoder->SetMute(bOnOff);
+  pthread_mutex_unlock(&m_lock_decoder_ptr);
+}
+
+void OMXPlayerAudio::SetDynamicRangeCompression(long drc)
+{
+  pthread_mutex_lock(&m_lock_decoder_ptr);
+  m_amplification = drc;
+  if(m_decoder)
+    m_decoder->SetDynamicRangeCompression(drc);
+  pthread_mutex_unlock(&m_lock_decoder_ptr);
 }
 
