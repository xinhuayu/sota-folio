
using System;
using System.IO;
using System.Text;
using System.Linq;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Web.Script.Serialization;
using System.Security.Cryptography;
using System.Text.RegularExpressions;
using System.Threading;
[StructLayout(LayoutKind.Sequential)] public struct Key { public Guid fmtid; public uint pid; public Key(string g,uint p){fmtid=new Guid(g);pid=p;} }
[ComImport,Guid("a1567595-4c2f-4574-a6fa-ecef917b9a40"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface Manager {
 void GetDevices(IntPtr names,ref uint count); void Refresh();
 void Friendly([MarshalAs(UnmanagedType.LPWStr)]string id,[Out,MarshalAs(UnmanagedType.LPWStr)]StringBuilder name,ref uint count);
}
[ComImport,Guid("625e2df8-6392-4cf0-9ad1-3cfa5f17775c"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface Device {
 void Open([MarshalAs(UnmanagedType.LPWStr)]string id,Values client); void Reserved(); void Content(out Content content); void Caps(); void Cancel(); void Close();
}
[ComImport,Guid("6a96ed84-7c73-4480-9938-bf5af477d426"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface Content {
 void EnumObjects(uint flags,[MarshalAs(UnmanagedType.LPWStr)]string parent,IntPtr filter,out ObjectIds enumerator); void Properties(out Properties properties); void Transfer(out Resources resources); void CreateOnly(Values values,[MarshalAs(UnmanagedType.LPWStr)]out string id); void CreateData(Values values,out IStream stream,ref uint optimal,ref IntPtr cookie); void Delete(uint options, Variants ids, ref Variants results);
}
[ComImport,Guid("10ece955-cf41-4728-bfa0-41eedf1bbf19"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface ObjectIds {
 void Next(uint count,[Out,MarshalAs(UnmanagedType.LPArray,ArraySubType=UnmanagedType.LPWStr,SizeParamIndex=0)]string[] values,out uint fetched);
}
[ComImport,Guid("7f6d695c-03df-4439-a809-59266beee3a6"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface Properties {
 void Supported(); void Attributes(); void GetValues([MarshalAs(UnmanagedType.LPWStr)]string id,IntPtr keys,out Values values); void SetValues([MarshalAs(UnmanagedType.LPWStr)]string id,Values values,out Values results);
}
[ComImport,Guid("fd8878ac-d841-4d17-891c-e6829cdb6934"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface Resources {
 void Supported(); void Attributes(); void GetStream([MarshalAs(UnmanagedType.LPWStr)]string id,ref Key key,uint mode,ref uint optimal,out IStream stream);
}
[ComImport,Guid("6848f6f2-3155-4f86-b6f5-263eeeab3143"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface Values {
 void Count(); void At(); void SetValue(ref Key key,ref PV value); void GetValue();
 void SetString(ref Key key,[MarshalAs(UnmanagedType.LPWStr)]string value);
 void GetString(ref Key key,[MarshalAs(UnmanagedType.LPWStr)]out string value);
 void SetUInt(ref Key key,uint value); void GetUInt(ref Key key,out uint value); void SetInt(); void GetInt(); void SetULong(ref Key key,ulong value); void GetULong(ref Key key,out ulong value);
}
[StructLayout(LayoutKind.Explicit,Size=24)] public struct PV { [FieldOffset(0)] public ushort vt; [FieldOffset(8)] public IntPtr ptr; }
[ComImport,Guid("89b2e422-4f1b-4316-bcef-a44afea83eb3"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface Variants { void Count(out uint count); void At(uint index,out PV value); void Add(ref PV value); }
[ComImport,Guid("88e04db3-1012-4d64-9996-f703a950d3f4"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)] interface DataObject {
 void Read(); void Write(); void Seek(); void SetSize(); void CopyTo(); void Commit(); void Revert(); void Lock(); void Unlock(); void Stat(); void Clone(); void GetObjectID([MarshalAs(UnmanagedType.LPWStr)]out string id);
}
[ComImport,Guid("dada2357-e0ad-492e-98db-dd61c53ba353"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface PropertyKeys { void Count(); void At(); void Add(ref Key key); }
public class Request {
 public string action, device, source, name, backup_folder, thumbnail, thumbnail_book_sha256;
 public bool replace_existing;
 public string transfer_id, previous_sha256;
}
class KindleUsb {
 static Content content;static Properties properties;static Resources resources;
 static IntPtr nameKeys;
 static Dictionary<string,Dictionary<string,string>> cache=new Dictionary<string,Dictionary<string,string>>();
 static string Prop(Values values,uint pid){var key=new Key("ef6b490d-5cd8-437a-affc-da8b60ee4a3c",pid);string text;try{values.GetString(ref key,out text);return text;}catch{return null;}}
 static Dictionary<string,string> Children(string parent){
  if(cache.ContainsKey(parent))return cache[parent];
  var result=new Dictionary<string,string>(StringComparer.OrdinalIgnoreCase); ObjectIds enumerator;
  content.EnumObjects(0,parent,IntPtr.Zero,out enumerator);
  try {while(true){var ids=new string[64];uint fetched;enumerator.Next(64,ids,out fetched);if(fetched==0)break;
   for(int i=0;i<fetched;i++){Values values;properties.GetValues(ids[i],nameKeys,out values);try{string name=Prop(values,12)??Prop(values,4);if(name!=null)result[name]=ids[i];}finally{Marshal.ReleaseComObject(values);}}
  }}finally{Marshal.ReleaseComObject(enumerator);}
  cache[parent]=result;return result;
 }
 static void DeleteOne(string id){
  var ids=(Variants)Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("08a99e2f-6d6d-4b80-af5a-baf2bcbe4cb9")));
  var pv=new PV{vt=31,ptr=Marshal.StringToCoTaskMemUni(id)};
  try{ids.Add(ref pv);}finally{Marshal.FreeCoTaskMem(pv.ptr);}
  Variants results=null;
  try{content.Delete(0,ids,ref results);}finally{if(results!=null)Marshal.ReleaseComObject(results);Marshal.ReleaseComObject(ids);}
 }
 static Key K(uint pid){return new Key("ef6b490d-5cd8-437a-affc-da8b60ee4a3c",pid);}
 static Values NewValues(){return (Values)Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("0c15d503-d017-47ce-9016-7b3f978721cc")));}
 static void String(Values v,uint pid,string text){var k=K(pid);v.SetString(ref k,text);}
 static void GuidValue(Values v,uint pid,string guid){var pv=new PV{vt=72,ptr=Marshal.AllocCoTaskMem(16)};Marshal.StructureToPtr(new Guid(guid),pv.ptr,false);try{var k=K(pid);v.SetValue(ref k,ref pv);}finally{Marshal.FreeCoTaskMem(pv.ptr);}}
 static string LocalPath(string path){
  if(path.StartsWith(@"\\?\"))return path;
  string full=Path.IsPathRooted(path)?path:Path.GetFullPath(path);
  return full.StartsWith(@"\\")?@"\\?\UNC\"+full.Substring(2):@"\\?\"+full;
 }
 static string HashFile(string path){using(var f=File.OpenRead(LocalPath(path)))using(var h=SHA256.Create())return BitConverter.ToString(h.ComputeHash(f)).Replace("-","").ToLowerInvariant();}
 static string HashDevice(string id){uint optimal=0;var k=new Key("e81e79be-34f0-41bf-b53f-f1a06ae87842",0);IStream stream;resources.GetStream(id,ref k,0,ref optimal,out stream);IntPtr got=Marshal.AllocHGlobal(4);try{using(var h=SHA256.Create()){var buf=new byte[1048576];while(true){Marshal.WriteInt32(got,0);stream.Read(buf,buf.Length,got);int n=Marshal.ReadInt32(got);if(n==0)break;h.TransformBlock(buf,0,n,null,0);}h.TransformFinalBlock(new byte[0],0,0);return BitConverter.ToString(h.Hash).Replace("-","").ToLowerInvariant();}}finally{Marshal.FreeHGlobal(got);Marshal.ReleaseComObject(stream);}}
 static string Name(string id){Values v;properties.GetValues(id,IntPtr.Zero,out v);try{return Prop(v,12)??Prop(v,4);}finally{Marshal.ReleaseComObject(v);}}
 static long Size(string id){Values v;properties.GetValues(id,IntPtr.Zero,out v);try{var k=K(11);ulong n;v.GetULong(ref k,out n);return checked((long)n);}finally{Marshal.ReleaseComObject(v);}}
 static void ReadBackup(string id,string path,long expected){
  uint optimal=0;var key=new Key("e81e79be-34f0-41bf-b53f-f1a06ae87842",0);IStream stream;
  resources.GetStream(id,ref key,0,ref optimal,out stream);IntPtr got=Marshal.AllocHGlobal(4);
  try{using(var output=new FileStream(LocalPath(path),FileMode.CreateNew,FileAccess.Write,FileShare.None)){
   byte[] buffer=new byte[1048576];long total=0;while(true){Marshal.WriteInt32(got,0);stream.Read(buffer,buffer.Length,got);int n=Marshal.ReadInt32(got);if(n==0)break;output.Write(buffer,0,n);total+=n;}
   output.Flush(true);if(total!=expected)throw new IOException("Original backup size mismatch; Kindle file kept.");
  }}finally{Marshal.FreeHGlobal(got);Marshal.ReleaseComObject(stream);}
 }
 static string ReplaceBook(string parent,string name,string oldId,string source,string expected,string backupRoot,string transferId,long oldSize,bool jpeg=false,string previous=null){
  if(System.String.IsNullOrWhiteSpace(backupRoot))throw new IOException("Choose a computer backup folder before replacing books.");
  if(System.String.IsNullOrEmpty(transferId))transferId=DateTime.UtcNow.ToString("yyyyMMdd-HHmmss")+"-"+Guid.NewGuid().ToString("N");
  if(!Regex.IsMatch(transferId,@"\A[0-9]{8}-[0-9]{6}-[a-f0-9]{32}\z"))throw new IOException("Invalid Kindle transfer identifier.");
  string session=Path.Combine(Path.GetFullPath(backupRoot),transferId);
  Directory.CreateDirectory(LocalPath(session));string backup=Path.Combine(session,name),manifest=Path.Combine(session,"Transfer.json");
  string oldHash=HashDevice(oldId);
  if(previous!=null && oldHash!=previous)throw new IOException("The Kindle file changed since the last transfer. Existing copy kept.");
  ReadBackup(oldId,backup,oldSize);
  if(HashFile(backup)!=oldHash||Size(oldId)!=oldSize||HashDevice(oldId)!=oldHash)throw new IOException("Original backup did not verify; Kindle file kept. Backup: "+backup);
  var json=new JavaScriptSerializer();
  Action<string> record=status=>File.WriteAllText(LocalPath(manifest),json.Serialize(new{status=status,target=name,backup=backup,original_sha256=oldHash,new_sha256=expected}),Encoding.UTF8);
  record("original backed up and SHA256 verified");bool removed=false;string newId=null;
  try{
   DeleteOne(oldId);removed=true;cache.Remove(parent);
   // Re-enumerate instead of querying a deleted WPD object, which can stall MTP.
   if(Children(parent).ContainsKey(name))throw new IOException("Original deletion was not confirmed.");
   newId=Upload(parent,name,source,jpeg);
   if(Name(newId)!=name||Size(newId)!=new FileInfo(source).Length||HashDevice(newId)!=expected)throw new IOException("Kindle replacement verification failed.");
   record("replaced and SHA256 verified");cache.Remove(parent);return backup;
  }catch(Exception error){
   string recovery="Original retained";
   if(removed){try{
    cache.Remove(parent);string present;
    bool originalPresent=false;
    if(Children(parent).TryGetValue(name,out present)){
     originalPresent=HashDevice(present)==oldHash;
     if(!originalPresent){
      // Remove only our returned upload object or a verified copy of the source.
      if(present!=newId&&HashDevice(present)!=expected)throw new IOException("Unexpected file at recovery target; backup retained");
      DeleteOne(present);
     }
    }
    if(!originalPresent){string restored=Upload(parent,name,backup,jpeg);if(HashDevice(restored)!=oldHash)throw new IOException("Restoration hash mismatch");}
    recovery=originalPresent?"Original retained":"Original restored";record("original retained or restored after transfer error");
   }catch(Exception restore){recovery="Check backup before retrying: "+restore.Message;record("transfer failed; backup retained for recovery");}}
   throw new IOException(error.Message+". "+recovery+". Permanent original backup: "+backup,error);
  }
 }
 static string Upload(string parent,string name,string local,bool jpeg=false){
  var v=NewValues();IStream stream=null;IntPtr cookie=IntPtr.Zero;uint optimal=0;
  try{
   String(v,3,parent);String(v,4,name);String(v,12,name);var sk=K(11);v.SetULong(ref sk,(ulong)new FileInfo(LocalPath(local)).Length);
   GuidValue(v,7,jpeg ? "ef2107d5-a52a-4243-a26b-62d4176d7603" : "0085e0a6-8d34-45d7-bc5c-447e59c73d48");
   GuidValue(v,6,jpeg ? "38010000-ae6c-4804-98ba-c57b46965fe7" : "30000000-ae6c-4804-98ba-c57b46965fe7");
   content.CreateData(v,out stream,ref optimal,ref cookie);
   IntPtr written=Marshal.AllocHGlobal(4);try{using(var input=File.OpenRead(LocalPath(local))){var buf=new byte[1048576];int n;while((n=input.Read(buf,0,buf.Length))>0){Marshal.WriteInt32(written,0);stream.Write(buf,n,written);if(Marshal.ReadInt32(written)!=n)throw new IOException("Incomplete USB write");}}}finally{Marshal.FreeHGlobal(written);}
   stream.Commit(0);string id;((DataObject)stream).GetObjectID(out id);return id;
  }finally{if(cookie!=IntPtr.Zero)Marshal.FreeCoTaskMem(cookie);if(stream!=null)Marshal.ReleaseComObject(stream);Marshal.ReleaseComObject(v);}
 }
 static string CopyThumbnail(string root, string local, string refreshBackup)
 {
    string name = Path.GetFileName(local);
    if (!Regex.IsMatch(name, @"\Athumbnail_[A-Za-z0-9_-]{1,100}_(EBOK|PDOC)_portrait\.jpg\z"))
        throw new IOException("The cover thumbnail filename is invalid.");

    using (var cacheLock = new Mutex(false, @"Local\EbookConverterKindleCoverCache"))
    {
        try
        {
            if (!cacheLock.WaitOne(TimeSpan.FromSeconds(30)))
                throw new IOException("The Kindle cover cache is busy.");
        }
        catch (AbandonedMutexException) { }
        try
        {
            string system, thumbnails;
            if (!Children(root).TryGetValue("system", out system))
                throw new IOException("The Kindle cover cache is unavailable over USB.");
            if (!Children(system).TryGetValue("thumbnails", out thumbnails))
            {
                var folder = NewValues();
                try
                {
                    String(folder, 3, system);
                    String(folder, 4, "thumbnails");
                    GuidValue(folder, 7, "27e2e392-a111-48e0-ab0c-e17705a05f85");
                    content.CreateOnly(folder, out thumbnails);
                }
                finally { Marshal.ReleaseComObject(folder); }
            }
            string expected = HashFile(local);
            string existing = Children(thumbnails).Keys.FirstOrDefault(k => System.String.Equals(k, name, StringComparison.OrdinalIgnoreCase));
            if (existing != null)
            {
                string id = Children(thumbnails)[existing];
                if (HashDevice(id) == expected) return "already present";
                if (System.String.IsNullOrWhiteSpace(refreshBackup))
                    throw new IOException("Existing Library cover differs. Kept it because replacement was not selected.");
                ReplaceBook(thumbnails, existing, id, local, expected, refreshBackup, null, Size(id), true);
                return "refreshed";
            }
            string created = Upload(thumbnails, name, local, jpeg: true);
            try
            {
                if (Name(created) != name || Size(created) != new FileInfo(LocalPath(local)).Length ||
                    HashDevice(created) != expected)
                    throw new IOException("The cover thumbnail did not pass USB read-back verification.");
            }
            catch
            {
                DeleteOne(created);
                throw;
            }
            return "added";
        }
        finally { cacheLock.ReleaseMutex(); }
    }
 }
 // Audit has read-only device access. Never use device names as local paths.
 static void Inventory(string parent,string prefix,List<Tuple<string,string,long>> books,int depth){
  if(depth>64)throw new IOException("Too many nested folders.");
  foreach(var pair in Children(parent)){
   string name=pair.Key, path=prefix+name;
   if(name.EndsWith(".sdr",StringComparison.OrdinalIgnoreCase)||name.StartsWith("."))continue;
   long size=-1;
   try{size=Size(pair.Value);}catch(COMException){}
   if(Regex.IsMatch(Path.GetExtension(name),@"^\.(kfx|azw[0-9]?|mobi|prc|epub|txt|pdf|kpf|cbz|cbr|docx?|html?|rtf|fb2|tpz|pobi|djvu)$",RegexOptions.IgnoreCase))
    books.Add(Tuple.Create(path,pair.Value,size));
   else if(size<=0)Inventory(pair.Value,path+"/",books,depth+1);
  }
 }
 static void Audit(string root,string response,JavaScriptSerializer json,string target){
  var books=new List<Tuple<string,string,long>>();
  string docs;
  if(!Children(root).TryGetValue("documents",out docs))throw new IOException("Kindle documents folder unavailable.");
  if(target!=null){
   string id;
   if(!target.StartsWith("documents/")||!Children(docs).TryGetValue(target.Substring(10),out id))
    throw new IOException("Book moved or removed. Scan again.");
   books.Add(Tuple.Create(target,id,Size(id)));
  }else{
  Inventory(docs,"documents/",books,0);
  string epub;
  if(Children(root).TryGetValue("EPUB Books",out epub))Inventory(epub,"EPUB Books/",books,0);
  }
  string folder=Path.GetDirectoryName(Path.GetFullPath(response));
  using(var log=new StreamWriter(Path.Combine(folder,"books.jsonl"),false,new UTF8Encoding(false))){
   log.AutoFlush=true;
   log.WriteLine(json.Serialize(new{total=books.Count}));
   for(int i=0;i<books.Count;i++){
    // Bound the temporary USB queue while the app decodes or compresses a book.
    if(i>=3){
     string prior=Path.Combine(folder,(i-3).ToString("D6")+Path.GetExtension(books[i-3].Item1).ToLowerInvariant());
     int polls=0;
     while(File.Exists(prior)){
      if(++polls>36000)throw new IOException("Audit reader stopped responding.");
      Thread.Sleep(100);
     }
    }
    var item=books[i];
    string local=i.ToString("D6")+Path.GetExtension(item.Item1).ToLowerInvariant(),error=null;
    try{ReadBackup(item.Item2,Path.Combine(folder,local),item.Item3);}
    catch(Exception e){error=e.Message;}
    log.WriteLine(json.Serialize(new{path=item.Item1,local=local,size=item.Item3,error=error}));
   }
  }
  File.WriteAllText(response,json.Serialize(new{total=books.Count}),Encoding.UTF8);
 }
 [STAThread] static int Main(string[] args){AppContext.SetSwitch("Switch.System.IO.UseLegacyPathHandling",false);AppContext.SetSwitch("Switch.System.IO.BlockLongPaths",false);Device device=null;
  try{
   var json=new JavaScriptSerializer{MaxJsonLength=int.MaxValue};var request=json.Deserialize<Request>(File.ReadAllText(args[0],Encoding.UTF8));
   var names=new Dictionary<string,string>();
   var manager=(Manager)Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("0af10cec-2ecd-4b92-9581-34f6ae0637f3")));
   manager.Refresh();uint count=0;manager.GetDevices(IntPtr.Zero,ref count);IntPtr pointers=Marshal.AllocCoTaskMem((int)count*IntPtr.Size);var devices=new List<string>();
   try{manager.GetDevices(pointers,ref count);for(int i=0;i<count;i++){IntPtr ptr=Marshal.ReadIntPtr(pointers,i*IntPtr.Size);string id=Marshal.PtrToStringUni(ptr);Marshal.FreeCoTaskMem(ptr);uint capacity=1024;var friendly=new StringBuilder((int)capacity);manager.Friendly(id,friendly,ref capacity);if(friendly.ToString().IndexOf("Kindle",StringComparison.OrdinalIgnoreCase)>=0){devices.Add(id);names[id]=friendly.ToString();}}}finally{Marshal.FreeCoTaskMem(pointers);Marshal.ReleaseComObject(manager);}
   if(request.action=="discover"){
    File.WriteAllText(args[1],json.Serialize(new{devices=devices.Select(id=>new{id=id,name=names[id],kind="mtp",path=""}).ToArray()}),Encoding.UTF8);return 0;
   }
   if(!devices.Contains(request.device))throw new IOException("The selected Kindle is disconnected. Your local book is saved.");
   device=(Device)Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("f7c0039a-4762-488a-b4b3-760ef9a1ba9b")));
   var client=(Values)Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("0c15d503-d017-47ce-9016-7b3f978721cc")));
   var access=new Key("204d9f0c-2292-4080-9f42-40664e70f859",9);client.SetUInt(ref access,request.action=="audit" ? 0x80000000u : 0xC0000000u); // GENERIC_READ | GENERIC_WRITE for explicitly requested transfers
   device.Open(request.device,client);Marshal.ReleaseComObject(client);device.Content(out content);content.Properties(out properties);content.Transfer(out resources);
   var selectedKeys=(PropertyKeys)Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("de2d022d-2480-43be-97f0-d1fa2cf98f4f")));
   try {
    foreach(uint property in new uint[]{4,12}){var key=K(property);selectedKeys.Add(ref key);}
    nameKeys=Marshal.GetComInterfaceForObject(selectedKeys,typeof(PropertyKeys));
   } finally { Marshal.ReleaseComObject(selectedKeys); }
   string root=null;
   foreach(var candidate in Children("DEVICE").Values){
    Values test;properties.GetValues(candidate,IntPtr.Zero,out test);
    try{var testKey=new Key("01a3057a-74d6-4e80-bea7-dc4c212ce50a",4);ulong capacityTest;test.GetULong(ref testKey,out capacityTest);if(capacityTest>0){root=candidate;break;}}
    catch{}finally{Marshal.ReleaseComObject(test);}
   }
   if(root==null)throw new IOException("Kindle storage properties unavailable");

   if(request.action=="audit"){Audit(root,args[1],json,request.name);return 0;}
   if(request.action!="copy"&&request.action!="verify")throw new IOException("Unknown transfer action");
   string source=Path.GetFullPath(request.source),extension=Path.GetExtension(source).ToLowerInvariant();
   if(!File.Exists(source)||(extension!=".kfx"&&extension!=".azw3"&&extension!=".epub"))throw new IOException("Choose an existing KFX, AZW3 or EPUB book");
   string name=request.name;
   if(System.String.IsNullOrWhiteSpace(name)||Path.GetFileName(name)!=name||name.IndexOfAny(new[]{'/',(char)92})>=0||Path.GetExtension(name).ToLowerInvariant()!=extension)throw new IOException("Invalid Kindle filename");
   string folderName=extension==".epub"?"EPUB Books":"documents";string parent;
   if(!Children(root).TryGetValue(folderName,out parent)){
    if(extension!=".epub"||request.action!="copy")throw new IOException("The Kindle book folder is unavailable. Use USB Drive Mode.");
    var v=NewValues();try{String(v,3,root);String(v,4,folderName);GuidValue(v,7,"27e2e392-a111-48e0-ab0c-e17705a05f85");content.CreateOnly(v,out parent);}finally{Marshal.ReleaseComObject(v);}
   }
   string expected=HashFile(source),objectId;bool existing=Children(parent).TryGetValue(name,out objectId);
   bool replaced=false;string backup=null;
   if(existing){
    long oldSize=Size(objectId);
    if(request.action=="copy" && request.replace_existing)
     File.WriteAllText(Path.Combine(Path.GetDirectoryName(Path.GetFullPath(args[1])),"existing-size.txt"),
                       oldSize.ToString(System.Globalization.CultureInfo.InvariantCulture));
    if(oldSize!=new FileInfo(source).Length||HashDevice(objectId)!=expected){
     if(request.action!="copy"||!request.replace_existing){File.WriteAllText(args[1],json.Serialize(new{kindle_skipped="A different book already uses this filename; the existing file was kept."}),Encoding.UTF8);return 0;}
     backup=ReplaceBook(parent,name,objectId,source,expected,request.backup_folder,request.transfer_id,oldSize,false,request.previous_sha256);replaced=true;
    }
   }else{
    if(request.action=="verify"||!System.String.IsNullOrEmpty(request.previous_sha256))throw new IOException("The requested Kindle copy was not found");
    objectId=Upload(parent,name,source);
    try{if(Name(objectId)!=name||Size(objectId)!=new FileInfo(source).Length||HashDevice(objectId)!=expected)throw new IOException("Kindle copy verification failed. Your local book is saved.");}catch{DeleteOne(objectId);throw;}
   }
   var result = new Dictionary<string, object> {
    {"kindle_copy", names[request.device] + "/" + folderName + "/" + name},
    {"kindle_verified", true},
    {"kindle_already_present", existing && !replaced},
    {"kindle_replaced", replaced},
    {"kindle_backup", backup}
   };
   if (request.action == "copy" && (extension == ".kfx" || extension == ".azw3") && !string.IsNullOrEmpty(request.thumbnail))
   {
    try
    {
     if (request.thumbnail_book_sha256 != expected)
        throw new IOException("The KFX changed while preparing its cover.");
     result["kindle_thumbnail"] = CopyThumbnail(root, request.thumbnail, request.replace_existing ? request.backup_folder : null);
    }
    catch (Exception error) { result["kindle_thumbnail_warning"] = error.Message; }
   }
   File.WriteAllText(args[1],json.Serialize(result),Encoding.UTF8);return 0;
  }catch(Exception e){try{File.WriteAllText(args[1],new JavaScriptSerializer().Serialize(new{error=e.Message}),Encoding.UTF8);}catch{}return 1;}finally{if(nameKeys!=IntPtr.Zero)Marshal.Release(nameKeys);if(device!=null){try{device.Close();}catch{}}}
 }
}

