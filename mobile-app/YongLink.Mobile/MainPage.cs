using ZXing.Net.Maui;
using ZXing.Net.Maui.Controls;
using System.Text.Json;
namespace YongLink.Mobile;
internal sealed class MainPage:ContentPage{
    readonly Entry origin=new(){Placeholder="https://PC.tailnet.ts.net",Keyboard=Keyboard.Url},name=new(){Placeholder="기기 이름",Text="내 모바일"},invite=new(){Placeholder="PC에서 발급한 64자리 코드",IsPassword=true};
    readonly Label status=new(),quotas=new(),job=new(),history=new(),collaboration=new(),completion=new();
    readonly CameraBarcodeReaderView scanner=new(){HeightRequest=250,IsVisible=false,IsDetecting=false};
    readonly Button scan=new(){Text="PC 연결 QR 스캔"},approveStage=new(){Text="위임된 협업 단계 승인"};
    readonly Label stageText=new(){TextColor=Color.FromArgb("#D4E0F1")};
    string stageDigest="",stagePreview="";
    readonly Picker models=new(){Title="연결된 AI 모델"};
    readonly Editor prompt=new(){Placeholder="AI에게 보낼 요청",MaxLength=2500,HeightRequest=120};
    readonly CheckBox follow=new();
    readonly Button pair=new(){Text="기기 등록 요청"},connect=new(){Text="저장된 기기 연결"},disconnect=new(){Text="이 기기 연결 해제"},send=new(){Text="PC에 요청"},cancel=new(){Text="현재 요청 취소"},historyBtn=new(){Text="내 작업 기록"},notify=new(){Text="완료 시 화면 알림 켜기"};
    readonly VerticalStackLayout panel=new(){Spacing=12};
    MobileClient? client;CancellationTokenSource? polling;bool busy,paired,canSend,foreground,notifyEnabled;
    string currentId="",currentState="",lastNotified="",lastRequestId="",lastRequestFingerprint="";
    readonly List<(string Provider,string Model,string Label)> choices=new();
    public MainPage(){
        Title="YongLink";BackgroundColor=Color.FromArgb("#101827");
        var header=new Label{Text="YongLink  /  Mobile",FontSize=28,FontAttributes=FontAttributes.Bold,TextColor=Colors.White};
        foreach(var l in new[]{status,quotas,job,history,collaboration}){l.TextColor=Color.FromArgb("#D4E0F1");l.LineBreakMode=LineBreakMode.WordWrap;}
        foreach(var e in new[]{origin,name,invite}){e.TextColor=Colors.White;e.PlaceholderColor=Color.FromArgb("#AEBED2");e.BackgroundColor=Color.FromArgb("#192840");}
        prompt.TextColor=models.TextColor=Colors.White;prompt.BackgroundColor=Color.FromArgb("#192840");models.BackgroundColor=Color.FromArgb("#192840");
        foreach(var b in new[]{pair,connect,disconnect,send,cancel,historyBtn,notify}){b.BackgroundColor=Color.FromArgb("#2563EB");b.TextColor=Colors.White;}
        Label L(string s)=>new(){Text=s,TextColor=Color.FromArgb("#AEBED2")};
        panel.Children.Add(header);panel.Children.Add(L("PC 연결 · Tailscale 사설 HTTPS · PC 승인 필요"));panel.Children.Add(origin);panel.Children.Add(scan);panel.Children.Add(scanner);panel.Children.Add(name);panel.Children.Add(invite);panel.Children.Add(pair);panel.Children.Add(connect);panel.Children.Add(disconnect);panel.Children.Add(status);
        panel.Children.Add(L("공식 사용량"));panel.Children.Add(quotas);panel.Children.Add(models);panel.Children.Add(prompt);
        panel.Children.Add(new HorizontalStackLayout{Children={follow,L("마지막 완료 답변 이어서 요청")}});panel.Children.Add(send);panel.Children.Add(cancel);panel.Children.Add(L("현재 작업"));panel.Children.Add(job);panel.Children.Add(historyBtn);panel.Children.Add(history);panel.Children.Add(L("PC에서 공유한 협업 진행 상태"));panel.Children.Add(collaboration);panel.Children.Add(stageText);panel.Children.Add(approveStage);panel.Children.Add(notify);panel.Children.Add(completion);completion.TextColor=Color.FromArgb("#86EFAC");
        Content=new ScrollView{Content=panel,Padding=20};
        scanner.Options=new BarcodeReaderOptions{Formats=BarcodeFormats.TwoDimensional,AutoRotate=true,Multiple=false};
        scan.Clicked+=async(_,_)=>{
            if(scanner.IsVisible){scanner.IsDetecting=false;scanner.IsVisible=false;return;}
            if(await Permissions.RequestAsync<Permissions.Camera>()!=PermissionStatus.Granted){SetStatus("카메라 권한 필요 · 등록 코드 직접 입력 가능");return;}
            scanner.IsVisible=true;scanner.IsDetecting=true;
        };
        scanner.BarcodesDetected+=(_,e)=>MainThread.BeginInvokeOnMainThread(()=>{
            if(!scanner.IsDetecting)return;
            try{
                var value=e.Results.FirstOrDefault()?.Value;if(string.IsNullOrEmpty(value)||value.Length>1024)return;
                using var d=JsonDocument.Parse(value);var x=d.RootElement;
                if(P(x,"version").ValueKind!=JsonValueKind.Number||P(x,"version").GetInt32()!=1)return;
                string u=S(x,"origin"),code=S(x,"invite");
                if(code.Length!=64||!code.All(Uri.IsHexDigit))return;
                using var test=new MobileClient(u,MobileClient.NewToken(),MobileClient.NewToken());
                scanner.IsDetecting=false;scanner.IsVisible=false;origin.Text=u;invite.Text=code;SetStatus("QR 확인 · 기기 등록 요청을 누르세요.");
            }catch(Exception){}
        });
        approveStage.Clicked+=async(_,_)=>await ApproveStage();
        pair.Clicked+=async(_,_)=>await Pair();connect.Clicked+=async(_,_)=>await Connect();disconnect.Clicked+=async(_,_)=>await Disconnect();
        send.Clicked+=async(_,_)=>await Submit();cancel.Clicked+=async(_,_)=>await Cancel();historyBtn.Clicked+=async(_,_)=>await History();
        notify.Clicked+=async(_,_)=>{
            notifyEnabled=!notifyEnabled;
#if ANDROID
            if(notifyEnabled&&OperatingSystem.IsAndroidVersionAtLeast(33)){
                await Permissions.RequestAsync<Permissions.PostNotifications>();
            }
#endif
            notify.Text=notifyEnabled?"완료 알림 끄기":"완료 알림 켜기";
        };
        Controls();status.Text="PC에서 모바일 연결을 시작하고 등록 코드를 발급하세요.";
    }
    protected override void OnAppearing(){base.OnAppearing();Resume();}
    protected override void OnDisappearing(){Suspend();base.OnDisappearing();}
    internal void Suspend(){foreground=false;polling?.Cancel();scanner.IsDetecting=false;scanner.IsVisible=false;}
    internal void Resume(){foreground=true;if(client!=null)StartPolling();}
    async Task SaveSession(MobileClient c)=>await SecureStorage.Default.SetAsync("yl-session-v1",JsonSerializer.Serialize(new{origin=c.Origin,token=c.Token,refresh=c.Refresh}));
    void Controls(){pair.IsEnabled=connect.IsEnabled=scan.IsEnabled=!busy&&client==null;disconnect.IsEnabled=!busy&&client!=null;send.IsEnabled=!busy&&paired&&canSend&&choices.Count>0;cancel.IsEnabled=!busy&&paired&&currentState is "pending" or "running";historyBtn.IsEnabled=!busy&&paired;approveStage.IsEnabled=!busy&&paired&&stageDigest.Length>0;follow.IsEnabled=paired&&currentState=="completed";}
    void SetStatus(string s){status.Text=s;Controls();}
    async Task Pair(){
        if(busy||client!=null)return;busy=true;Controls();
        try{
            var c=new MobileClient(origin.Text?.Trim()??"",MobileClient.NewToken(),MobileClient.NewToken());
            try{
                var r=await c.Call("pair",new{invite=invite.Text?.Trim()??"",name=name.Text?.Trim()??"",token=c.Token,refresh=c.Refresh});
                if(r.Code!=202)throw new InvalidOperationException("등록 코드 오류/만료");
                client=c;invite.Text="";SetStatus("PC에서 기기 등록을 승인하세요.");StartPolling();
            }catch{c.Dispose();throw;}
        }catch(Exception e){SetStatus("등록 실패: "+e.GetType().Name);}
        finally{busy=false;Controls();}
    }
    async Task Connect(){
        if(busy||client!=null)return;busy=true;Controls();
        try{
            string? raw=await SecureStorage.Default.GetAsync("yl-session-v1");
            if(raw==null){SetStatus("저장된 기기 없음");return;}
            using var d=JsonDocument.Parse(raw);var x=d.RootElement;
            client=new MobileClient(S(x,"origin"),S(x,"token"),S(x,"refresh"));origin.Text=client.Origin;paired=true;StartPolling();
        }catch(Exception){SetStatus("저장된 인증 불러오기 실패");}
        finally{busy=false;Controls();}
    }
    async Task Disconnect(){
        if(busy)return;polling?.Cancel();var c=client;client=null;c?.Dispose();paired=canSend=false;currentId=currentState="";choices.Clear();models.ItemsSource=null;prompt.Text="";job.Text=history.Text=quotas.Text=collaboration.Text=stageText.Text="";stageDigest=stagePreview="";follow.IsChecked=false;lastRequestId=lastRequestFingerprint="";SecureStorage.Default.Remove("yl-session-v1");SetStatus("로컬 인증 제거됨 · PC 기기 목록에서 접근도 폐기할 수 있습니다.");await Task.CompletedTask;
    }
    void StartPolling(){polling?.Cancel();polling=new();_=Poll(polling.Token);}
    static string S(JsonElement x,string k)=>x.ValueKind==JsonValueKind.Object&&x.TryGetProperty(k,out var v)&&v.ValueKind==JsonValueKind.String?v.GetString()??"":"";
    static JsonElement P(JsonElement x,string k)=>x.ValueKind==JsonValueKind.Object&&x.TryGetProperty(k,out var v)?v:default;
    static IEnumerable<JsonElement> A(JsonElement x)=>x.ValueKind==JsonValueKind.Array?x.EnumerateArray().ToArray():Array.Empty<JsonElement>();
    async Task Poll(CancellationToken ct){
        var c=client;var started=DateTimeOffset.UtcNow;
        while(c!=null&&c==client&&!ct.IsCancellationRequested&&foreground){
            try{
                var r=await c.Call("status",ct:ct);
                if(ct.IsCancellationRequested||c!=client)return;
                if(r.Code==401){
                    canSend=false;
                    if(paired){
                        if(!await c.Rotate(ct)){await Disconnect();SetStatus("인증 만료/폐기 · 재등록 필요");return;}
                        await SaveSession(c);continue;
                    }
                    if(DateTimeOffset.UtcNow-started>TimeSpan.FromMinutes(5)){await Disconnect();SetStatus("승인 시간 초과 · 재등록 필요");return;}
                    SetStatus("PC 기기 등록 승인 대기 중");
                }else if(r.Code==200){
                    if(!paired){await SaveSession(c);paired=true;}
                    Render(r.Data);SetStatus("연결됨 · 새 요청은 PC 승인 필요");
                    try{
                        await foreach(var snapshot in c.Watch(ct)){
                            if(ct.IsCancellationRequested||c!=client)return;
                            Render(snapshot);SetStatus("실시간 연결 · 새 요청은 PC 승인 필요");
                        }
                    }catch(OperationCanceledException) when(ct.IsCancellationRequested){return;}
                    catch(Exception){SetStatus("실시간 연결 중단 · REST 상태 조회로 전환");}
                }else{canSend=false;SetStatus("PC 응답 오류 "+r.Code);}
            }catch(OperationCanceledException) when(ct.IsCancellationRequested){return;}
            catch(Exception){canSend=false;SetStatus("PC 오프라인/네트워크 오류 · 재연결 중");}
            try{await Task.Delay(2000,ct);}catch(OperationCanceledException){return;}
        }
    }
    void Render(JsonElement data){
        var next=A(P(data,"models")).Select(x=>(S(x,"provider"),S(x,"model"),S(x,"label"))).ToArray();
        if(!choices.SequenceEqual(next)){var selected=models.SelectedIndex>=0&&models.SelectedIndex<choices.Count?choices[models.SelectedIndex]:default;choices.Clear();choices.AddRange(next);models.ItemsSource=choices.Select(x=>x.Label).ToList();models.SelectedIndex=choices.Count==0?-1:Math.Max(0,choices.IndexOf(selected));}
        quotas.Text=string.Join("\n",A(P(data,"quotas")).Select(x=>S(x,"label")+" · "+S(x,"summary")));
        var j=P(data,"job");currentId=S(j,"id");currentState=S(j,"state");
        var tokens=P(j,"tokens");job.Text=currentId==""?"작업 없음":currentState+" · "+S(j,"provider")+"\n"+S(j,"output")+(tokens.ValueKind==JsonValueKind.Number?"\n공식 총 토큰: "+tokens.GetRawText():"");
        canSend=P(data,"busy").ValueKind==JsonValueKind.False;
        collaboration.Text=string.Join("\n",A(P(P(data,"collaboration"),"steps")).Select(x=>S(x,"role")+" · "+S(x,"provider")+" · "+S(x,"state")));
        if(notifyEnabled&&currentId!=""&&currentState is "completed" or "failed" or "interrupted"&&lastNotified!=currentId){lastNotified=currentId;completion.Text="작업 종료 · "+currentState;NotifyCompletion(currentState);}
        var offer=P(data,"stageOffer");stageDigest=S(offer,"digest");stagePreview=S(offer,"preview");
        stageText.Text=stageDigest==""?"위임된 협업 승인 없음":"PC에서 위임한 단계 · 전송 원문:\n"+stagePreview;
        if(currentState!="completed")follow.IsChecked=false;Controls();
    }
    async Task ApproveStage(){
        if(busy||client==null||!paired||stageDigest=="")return;
        string digest=stageDigest,preview=stagePreview;
        if(!await DisplayAlertAsync("협업 단계 승인","화면에 표시된 전송 원문과 모델을 모두 확인했나요? 승인 시 AI 사용량이 발생할 수 있습니다.","현재 단계 승인","취소"))return;
        if(stageDigest!=digest||stagePreview!=preview){SetStatus("단계 내용 변경됨 · 다시 확인");return;}
        busy=true;Controls();try{var r=await client.Call("collaboration/approve",new{provider="approve",model="",prompt=digest});if(r.Code==202){stageDigest=stagePreview="";stageText.Text="승인 전달 · PC 실행 상태 확인";}else SetStatus("승인 거절 "+r.Code);}
        catch(Exception){SetStatus("승인 결과 미확인 · 상태를 확인하세요.");}finally{busy=false;Controls();}
    }
    void NotifyCompletion(string state){
#if ANDROID
        try{
            var ctx=Android.App.Application.Context;
            var manager=(Android.App.NotificationManager?)ctx.GetSystemService(Android.Content.Context.NotificationService);
            if(manager==null||!manager.AreNotificationsEnabled())return;
            const string channel="yonglink-jobs";
            manager.CreateNotificationChannel(new Android.App.NotificationChannel(channel,"YongLink 작업",Android.App.NotificationImportance.Default));
            var n=new Android.App.Notification.Builder(ctx,channel).SetSmallIcon(Android.Resource.Drawable.IcDialogInfo).SetContentTitle("YongLink 작업 상태").SetContentText("작업 종료 · "+state).SetAutoCancel(true).Build();
            manager.Notify(1,n);
        }catch(Exception){}
#endif
    }
    async Task Submit(){
        if(busy||!paired||!canSend||client==null||models.SelectedIndex<0||models.SelectedIndex>=choices.Count||string.IsNullOrWhiteSpace(prompt.Text))return;
        busy=true;Controls();try{
            var c=choices[models.SelectedIndex];var body=prompt.Text.Trim();string? prev=follow.IsChecked?currentId:null;
            string fingerprint=JsonSerializer.Serialize(new{c.Provider,c.Model,body,prev});
            if(fingerprint!=lastRequestFingerprint){lastRequestFingerprint=fingerprint;lastRequestId=Guid.NewGuid().ToString("N");}
            var r=await client.Call("request",new{provider=c.Provider,model=c.Model,prompt=body,requestId=lastRequestId,previousId=prev});
            if(r.Code is 200 or 202){prompt.Text="";lastRequestFingerprint=lastRequestId="";canSend=false;SetStatus("요청 전달 · PC 승인 대기");}
            else SetStatus("요청 거절 "+r.Code+" · 모델/문맥/PC 상태 확인");
        }catch(Exception){SetStatus("전송 결과 미확인 · 같은 입력으로 재시도하면 동일 요청 ID 사용");}
        finally{busy=false;Controls();}
    }
    async Task Cancel(){if(busy||client==null||!paired||currentId=="")return;if(!await DisplayAlertAsync("작업 취소","이미 사용한 토큰은 복구되지 않습니다.","취소 요청","유지"))return;busy=true;Controls();try{var r=await client.Call("cancel",new{provider="cancel",model="",prompt=currentId});SetStatus("취소 요청 결과 "+r.Code);}catch(Exception){SetStatus("취소 결과 미확인");}finally{busy=false;Controls();}}
    async Task History(){if(busy||client==null||!paired)return;busy=true;Controls();try{var r=await client.Call("history");if(r.Code==200)history.Text=string.Join("\n\n",A(P(r.Data,"jobs")).Select(x=>S(x,"state")+" · "+S(x,"provider")+"\n"+S(x,"prompt")+"\n"+S(x,"output")));else SetStatus("기록 조회 실패 "+r.Code);}catch(Exception){SetStatus("기록 조회 오류");}finally{busy=false;Controls();}}
}
